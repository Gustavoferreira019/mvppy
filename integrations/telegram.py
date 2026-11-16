"""Telegram delivery backed by an on-disk notification outbox."""

import json
import logging
import os
from pathlib import Path
from threading import Event, Thread

import requests
import yaml

from .outbox import NotificationOutbox


LOGGER = logging.getLogger("vigilai.telegram")
# Product policy: avoid uploading large evidence even when Telegram accepts it.
MAX_DOCUMENT_BYTES = 8 * 1024 * 1024


class DeliveryError(RuntimeError):
    def __init__(self, message, retryable=True):
        super().__init__(message)
        self.retryable = retryable


class TelegramNotifier:
    def __init__(self, chat_id, token_env="VIGILAI_TELEGRAM_BOT_TOKEN", outbox_path=None,
                 config_path=None):
        self.chat_id = str(chat_id).strip()
        self.token_env = str(token_env).strip()
        if not self.chat_id:
            raise ValueError("Configure o chat_id do Telegram")
        if not os.environ.get(self.token_env):
            raise ValueError(f"Defina a variável de ambiente {self.token_env} para habilitar o Telegram")
        self.outbox = NotificationOutbox(outbox_path or Path("state/telegram-outbox.sqlite3"))
        self.config_path = Path(config_path) if config_path else None
        self.stop_event = Event()
        self.wakeup = Event()
        self.worker_error = None
        self.worker = Thread(target=self._run, daemon=True, name="vigilai-telegram")
        self.worker.start()

    def _request(self, method, *, data, files=None, timeout=15):
        token = os.environ.get(self.token_env)
        if not token:
            raise DeliveryError("Token do Telegram indisponível", retryable=False)
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{token}/{method}",
                data=data,
                files=files,
                timeout=timeout,
            )
            payload = response.json()
        except (requests.RequestException, ValueError) as error:
            # Requests exceptions may include the URL, which holds the token.
            raise DeliveryError(f"Falha de transporte Telegram ({type(error).__name__})") from None
        if response.status_code != 200 or not payload.get("ok"):
            retryable = response.status_code == 429 or response.status_code >= 500
            raise DeliveryError(f"Telegram recusou {method}: HTTP {response.status_code}", retryable)
        result = payload.get("result") or {}
        return result.get("message_id") if isinstance(result, dict) else None

    def _enqueue(self, case_id, kind, payload, file_path=None):
        if self.outbox.enqueue(case_id, kind, payload, file_path):
            self.wakeup.set()

    def alert(self, case):
        case_id = case["case_id"]
        text = (
            f"VIGIL.AI · {case_id}\n"
            "Possível ocorrência para revisão. O clipe curto está terminando de ser gravado e será enviado em seguida. "
            "O sistema não confirma furto nem pagamento."
        )
        self._enqueue(case_id, "alert", {"chat_id": self.chat_id, "text": text})

    def evidence(self, case, video_path):
        case_id = case["case_id"]
        self._enqueue(case_id, "evidence", {"chat_id": self.chat_id}, video_path)

    def unavailable(self, case_id, reason):
        self._enqueue(case_id, "unavailable", {
            "chat_id": self.chat_id,
            "text": f"VIGIL.AI · {case_id}\n{reason} Consulte Revisar ocorrências no computador do VIGIL.AI.",
        })

    def camera_offline(self, outage_id, camera_name, elapsed_seconds):
        self._enqueue(outage_id, "camera_offline", {
            "chat_id": self.chat_id,
            "text": (
                f"VIGIL.AI · Câmera {camera_name} sem imagem há {int(elapsed_seconds)} segundos. "
                "O monitoramento desta fonte está temporariamente indisponível."
            ),
        })

    def camera_recovered(self, outage_id, camera_name, elapsed_seconds):
        self._enqueue(outage_id, "camera_recovered", {
            "chat_id": self.chat_id,
            "text": (
                f"VIGIL.AI · Câmera {camera_name} voltou a transmitir. "
                f"Tempo sem imagem: {int(elapsed_seconds)} segundos."
            ),
        })

    def _deliver(self, job):
        if job.get("key") and self.outbox.is_cancelled(job["key"]):
            return None
        data = json.loads(job["payload"])
        if str(data.get("chat_id", "")) != self.chat_id:
            raise DeliveryError("Destino do Telegram alterado; envio antigo cancelado", retryable=False)
        if self.config_path is not None:
            try:
                config = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
                current = (config.get("pilot") or {}).get("telegram") or {}
            except (OSError, yaml.YAMLError):
                raise DeliveryError("Configuração do Telegram indisponível") from None
            if not current.get("enabled") or str(current.get("chat_id", "")) != self.chat_id:
                raise DeliveryError("Grupo desvinculado ou alterado; envio cancelado", retryable=False)
        if job["kind"] != "evidence":
            return self._request("sendMessage", data=data, timeout=15)
        video_path = Path(job["file_path"])
        try:
            size = video_path.stat().st_size
        except OSError as error:
            raise DeliveryError(f"Arquivo de evidência indisponível ({type(error).__name__})") from None
        if size > MAX_DOCUMENT_BYTES:
            return self._request("sendMessage", data={
                **data,
                "text": f"VIGIL.AI · {job['case_id']}\nO clipe de evidência excede o limite de 8 MB para envio. "
                        "Abra Revisar ocorrências no computador do VIGIL.AI e baixe o vídeo.",
            })
        try:
            with video_path.open("rb") as stream:
                return self._request(
                    "sendDocument",
                    data={**data, "caption": f"{job['case_id']} · clipe para revisão humana"},
                    files={"document": (f"{job['case_id']}-evidencia.mp4", stream, "video/mp4")},
                    timeout=180,
                )
        except OSError as error:
            raise DeliveryError(f"Falha ao ler evidência ({type(error).__name__})") from None

    def process_pending(self):
        """Process all currently due jobs; useful for startup and diagnostics."""
        processed = 0
        while (job := self.outbox.next_due()) is not None:
            try:
                message_id = self._deliver(job)
                self.outbox.delivered(job["key"], message_id)
                LOGGER.info("Notificação %s entregue ao Telegram", job["key"])
            except DeliveryError as error:
                self.outbox.failed(job["key"], error, error.retryable)
                LOGGER.warning("Notificação %s falhou: %s", job["key"], error)
            except Exception as error:
                self.outbox.failed(job["key"], type(error).__name__, True)
                LOGGER.exception("Falha inesperada na notificação %s", job["key"])
            processed += 1
        return processed

    def _run(self):
        while not self.stop_event.is_set():
            try:
                self.process_pending()
                self.worker_error = None
            except Exception as error:
                self.worker_error = type(error).__name__
                LOGGER.exception("Falha na fila persistente do Telegram")
            self.wakeup.wait(timeout=2)
            self.wakeup.clear()
        try:
            self.process_pending()
        except Exception:
            LOGGER.exception("Falha ao encerrar fila persistente do Telegram")

    def status(self):
        counts = self.outbox.counts()
        if self.worker_error:
            counts["worker_error"] = self.worker_error
        return counts

    def close(self):
        self.stop_event.set()
        self.wakeup.set()
        self.worker.join(timeout=185)
        if self.worker.is_alive():
            LOGGER.error("Fila Telegram não encerrou antes do timeout; entregas pendentes persistem no disco")
            return
        self.outbox.close()
