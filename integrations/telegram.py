"""Telegram delivery backed by an on-disk notification outbox."""

import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from threading import Event, Thread

import requests
import yaml

from .outbox import NotificationOutbox
from .activation_probe import PREFIX, confirm_probe, local_database
from monitoring_activation import direct_destination
from recording.review import CASE_ID, case_path, read_available_case, review_case


LOGGER = logging.getLogger("vigilai.telegram")
# Product policy: avoid uploading large evidence even when Telegram accepts it.
MAX_DOCUMENT_BYTES = 8 * 1024 * 1024
# Moment of the customer's exit, kept in the queued payload only to measure
# delivery time; never sent to Telegram or to the hub.
EVENT_AT_KEY = "_event_at"


def _event_at(case):
    try:
        return float(case.get("ended_at") or 0) or None
    except (TypeError, ValueError):
        return None
REVIEW_CALLBACK = re.compile(r"\Areview:(C-[A-F0-9]{12}):(not_paid|paid|false_alarm)\Z")
CLIPS_COMMAND = re.compile(r"/clipes(?:@[A-Za-z0-9_]+)?\Z", re.I)
REVIEW_LABELS = {"not_paid": "Não pago", "paid": "Pago", "false_alarm": "Alarme falso"}
REASON_LABELS = {
    "totem_nao_observado": "não foi observada passagem no Totem",
    "caixa_nao_observado": "não foi observada passagem no Totem",
    "tempo_no_totem_curto": "tempo observado no Totem abaixo do limite configurado",
    "tempo_no_caixa_curto": "tempo observado no Totem abaixo do limite configurado",
    "possivel_ocultacao": "possível ocultação de item",
    "mao_na_bolsa": "mão levada à mochila ou bolsa antes do Totem",
    "associacao_incerta": "associação entre pessoa, item ou câmeras incerta",
}


class DeliveryError(RuntimeError):
    def __init__(self, message, retryable=True):
        super().__init__(message)
        self.retryable = retryable


class TelegramNotifier:
    # Optional observability.metrics.MetricsLog, set by the core.
    metrics = None
    delivery_allowed = None

    def __init__(self, chat_id, token_env="VIGILAI_TELEGRAM_BOT_TOKEN", outbox_path=None,
                 config_path=None, store_name="", reviewer_id="", review_directory=None,
                 delivery_allowed=None):
        self.chat_id = str(chat_id).strip()
        self.token_env = str(token_env).strip()
        if not self.chat_id:
            raise ValueError("Configure o chat_id do Telegram")
        if not os.environ.get(self.token_env):
            raise ValueError(f"Defina a variável de ambiente {self.token_env} para habilitar o Telegram")
        self.outbox = NotificationOutbox(outbox_path or Path("state/telegram-outbox.sqlite3"))
        self.config_path = Path(config_path) if config_path else None
        self.store_name = str(store_name).strip()[:80]
        self.reviewer_id = str(reviewer_id).strip()
        self.review_directory = Path(review_directory) if review_directory else None
        self.delivery_allowed = delivery_allowed
        self.stop_event = Event()
        self.wakeup = Event()
        self.worker_error = None
        self.worker = Thread(target=self._run, daemon=True, name="vigilai-telegram")
        self.worker.start()
        self.review_worker = None
        self.review_error = None
        if self.reviewer_id and self.config_path is not None and self.review_directory is not None:
            self.review_worker = Thread(target=self._review_loop, daemon=True,
                                        name="vigilai-telegram-review")
            self.review_worker.start()

    def _request_result(self, method, *, data, files=None, timeout=15):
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
        return payload.get("result")

    def _request(self, method, *, data, files=None, timeout=15):
        result = self._request_result(method, data=data, files=files, timeout=timeout) or {}
        return result.get("message_id") if isinstance(result, dict) else None

    def _enqueue(self, case_id, kind, payload, file_path=None):
        if self.outbox.enqueue(case_id, kind, payload, file_path):
            self.wakeup.set()

    def alert(self, case):
        case_id = case["case_id"]
        text = self._case_summary(case) + "\nClipe em preparação; será enviado em seguida quando disponível."
        self._enqueue(case_id, "alert", {"chat_id": self.case_destination(case), "text": text,
                                         EVENT_AT_KEY: _event_at(case)})

    def case_destination(self, case):
        return case.get("telegram_binding") or self.chat_id

    def evidence(self, case, video_path):
        case_id = case["case_id"]
        photo = Path(video_path).with_name("retirada.jpg")
        destination = self.case_destination(case)
        if case.get("pickup_photo") == photo.name and photo.is_file():
            self._enqueue(case_id, "pickup_photo", {
                "chat_id": destination, "caption": f"VIGIL.AI · {case_id} · Retirada observada",
            }, photo)
        payload = {"chat_id": destination, "caption": self._case_summary(case)[:900],
                   EVENT_AT_KEY: _event_at(case)}
        if self.reviewer_id:
            payload["reply_markup"] = self._review_markup(case_id)
        self._enqueue(case_id, "evidence", payload, video_path)

    def _case_summary(self, case):
        store = str(case.get("store_name") or self.store_name or "Loja não identificada").strip()[:80]
        exit_fact = next((fact for fact in reversed(case.get("facts") or [])
                          if fact.get("type") == "exit"), {})
        camera = str(exit_fact.get("camera_id") or "não identificada")[:80]
        occurred_at = float(case.get("ended_at") or 0)
        moment = datetime.fromtimestamp(occurred_at).strftime("%d/%m/%Y %H:%M:%S") if occurred_at else "não informado"
        reasons = list(dict.fromkeys(REASON_LABELS.get(reason, str(reason).replace("_", " "))
                                     for item in case.get("items") or []
                                     for reason in item.get("reasons") or []))
        motive = "; ".join(reasons) if reasons else "ver indícios no painel"
        level = "Atenção" if case.get("severity") == "attention" else "Revisar"
        uncertainty = " Associação entre pessoa e item incerta." if case.get("identity_uncertain") else ""
        return (f"VIGIL.AI · {case['case_id']}\nLoja: {store}\nNível: {level}\nHorário: {moment}\n"
                f"Câmera de saída: {camera}\nIndício: {motive}.{uncertainty}\n"
                "Possível ocorrência para revisão; as imagens não confirmam pagamento nem furto.")

    @staticmethod
    def _review_markup(case_id):
        return json.dumps({"inline_keyboard": [[
            {"text": "Não pago", "callback_data": f"review:{case_id}:not_paid"},
            {"text": "Pago", "callback_data": f"review:{case_id}:paid"},
            {"text": "Alarme falso", "callback_data": f"review:{case_id}:false_alarm"},
        ]]}, ensure_ascii=False)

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
        self._require_live_case(job.get("case_id", ""))
        data = json.loads(job["payload"])
        data.pop(EVENT_AT_KEY, None)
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
        if job["kind"] == "pickup_photo":
            try:
                with Path(job["file_path"]).open("rb") as photo:
                    return self._request("sendPhoto", data=data, files={"photo": ("retirada.jpg", photo, "image/jpeg")})
            except OSError:
                raise DeliveryError("Imagem de retirada indisponível", retryable=False) from None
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
                "text": f"{data.get('caption') or ('VIGIL.AI · ' + job['case_id'])}\n"
                        "O clipe de evidência excede o limite de 8 MB para envio. "
                        "Abra Revisar ocorrências no computador do VIGIL.AI e baixe o vídeo.",
            })
        try:
            with video_path.open("rb") as stream:
                return self._request(
                    "sendDocument",
                    data=data,
                    files={"document": (f"{job['case_id']}-evidencia.mp4", stream, "video/mp4")},
                    timeout=180,
                )
        except OSError as error:
            raise DeliveryError(f"Falha ao ler evidência ({type(error).__name__})") from None

    def _require_live_case(self, case_id):
        if self.review_directory is None or not CASE_ID.fullmatch(case_id):
            return None
        try:
            _, deadline = read_available_case(self.review_directory, case_id)
        except FileNotFoundError:
            raise DeliveryError("Ocorrência excluída ou vencida", retryable=False) from None
        return deadline

    def _case_is_available(self, case_id):
        try:
            self._require_live_case(case_id)
            return True
        except DeliveryError:
            return False

    def _answer_callback(self, callback_id, message):
        if not callback_id:
            return
        try:
            self._request("answerCallbackQuery", data={"callback_query_id": callback_id,
                                                       "text": message[:200]})
        except DeliveryError as error:
            LOGGER.warning("Resposta ao botão Telegram falhou: %s", error)

    def _handle_callback(self, callback):
        callback_id = str(callback.get("id") or "")
        if str(callback.get("data") or "").startswith(PREFIX) and self.config_path is not None:
            try:
                current = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
                destination, _, _, _ = direct_destination(current)
                with local_database(self.config_path.parent.parent) as db:
                    answer = confirm_probe(db, "local", destination, callback)
            except (OSError, yaml.YAMLError):
                answer = "Configuração indisponível. Tente novamente."
            return self._answer_callback(callback_id, answer)
        match = REVIEW_CALLBACK.fullmatch(str(callback.get("data") or ""))
        if not match:
            self._answer_callback(callback_id, "Ação não reconhecida.")
            return
        case_id, decision = match.groups()
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        sender = callback.get("from") or {}
        message_id = message.get("message_id")
        try:
            current = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {}
            telegram = (current.get("pilot") or {}).get("telegram") or {}
        except (OSError, yaml.YAMLError):
            self._answer_callback(callback_id, "Configuração indisponível. Tente novamente.")
            return
        if (not telegram.get("enabled") or str(telegram.get("chat_id")) != self.chat_id or
                str(chat.get("id")) != self.chat_id):
            self._answer_callback(callback_id, "Grupo não autorizado para esta instalação.")
            return
        if str(sender.get("id")) != str(telegram.get("reviewer_id") or ""):
            self._answer_callback(callback_id, "Somente a pessoa vinculada pode concluir este caso.")
            return
        if message_id != self.outbox.sent_message_id(case_id, "evidence"):
            self._answer_callback(callback_id, "Mensagem de evidência não reconhecida.")
            return
        try:
            if not case_path(self.review_directory, case_id).is_file():
                raise FileNotFoundError(case_id)
            review = review_case(self.review_directory, case_id, decision, "",
                                 source="telegram", actor_id=sender["id"], allow_change=False)
        except (OSError, ValueError):
            LOGGER.warning("Revisão Telegram rejeitada para caso %s", case_id)
            self._answer_callback(callback_id, "Caso indisponível. Consulte o painel.")
            return
        label = REVIEW_LABELS.get(review.get("decision"), "Revisado no painel")
        self._answer_callback(callback_id, f"Caso classificado: {label}.")
        base = str(message.get("caption") or message.get("text") or f"VIGIL.AI · {case_id}")
        base = base.split("\nRevisão:", 1)[0]
        result_text = f"{base}\nRevisão: {label} · {review.get('reviewed_at', '')}"
        field = "caption" if message.get("caption") is not None else "text"
        method = "editMessageCaption" if field == "caption" else "editMessageText"
        try:
            self._request(method, data={"chat_id": self.chat_id, "message_id": message_id,
                                        field: result_text[:1024] if field == "caption" else result_text[:4096],
                                        "reply_markup": json.dumps({"inline_keyboard": []})})
        except DeliveryError as error:
            LOGGER.warning("Caso %s foi revisado, mas a mensagem Telegram não foi atualizada: %s",
                           case_id, error)

    def _review_loop(self):
        key = f"callback_offset:{self.chat_id}"
        while not self.stop_event.is_set():
            try:
                offset = int(self.outbox.state_value(key, "0"))
                updates = self._request_result("getUpdates", data={
                    "offset": offset, "limit": 20, "timeout": 5,
                    "allowed_updates": json.dumps(["callback_query", "message"]),
                }, timeout=12) or []
                for update in updates:
                    update_id = int(update["update_id"])
                    if update_id < offset:
                        continue
                    if update.get("callback_query"):
                        self._handle_callback(update["callback_query"])
                    elif update.get("message"):
                        message = update["message"]
                        if (CLIPS_COMMAND.fullmatch(str(message.get("text") or "").strip()) and
                                str((message.get("chat") or {}).get("id")) == self.chat_id and
                                str((message.get("from") or {}).get("id")) == self.reviewer_id):
                            self.release_clips(update_id)
                    offset = update_id + 1
                    self.outbox.set_state_value(key, offset)
                self.review_error = None
            except DeliveryError as error:
                self.review_error = str(error)
                LOGGER.warning("Consulta de revisões Telegram falhou: %s", error)
                self.stop_event.wait(5)
            except Exception as error:
                self.review_error = type(error).__name__
                LOGGER.exception("Falha ao processar revisão Telegram")
                self.stop_event.wait(5)

    def process_pending(self):
        """Process all currently due jobs; useful for startup and diagnostics."""
        processed = 0
        if self.delivery_allowed is not None and not self.delivery_allowed():
            return processed
        self.outbox.summarize_overflow(self.chat_id)
        while (self.delivery_allowed is None or self.delivery_allowed()) and (
            job := self.outbox.next_due()
        ) is not None:
            try:
                message_id = self._deliver(job)
                self.outbox.delivered(job["key"], message_id)
                LOGGER.info("Notificação %s entregue ao Telegram", job["key"])
                self._record_delivery(job)
            except DeliveryError as error:
                self.outbox.failed(job["key"], error, error.retryable)
                LOGGER.warning("Notificação %s falhou: %s", job["key"], error)
            except Exception as error:
                self.outbox.failed(job["key"], type(error).__name__, True)
                LOGGER.exception("Falha inesperada na notificação %s", job["key"])
            processed += 1
        return processed

    def _record_delivery(self, job):
        """Pilot metric: time from the customer's exit to the message on Telegram."""
        if job.get("kind") not in ("alert", "evidence"):
            return
        try:
            event_at = float(json.loads(job["payload"]).get(EVENT_AT_KEY) or 0)
        except (TypeError, ValueError):
            return
        if event_at <= 0:
            return
        seconds = max(0.0, time.time() - event_at)
        LOGGER.info("Caso %s: %s entregue %.0f s após a saída", job["case_id"],
                    "alerta" if job["kind"] == "alert" else "clipe", seconds)
        if self.metrics is not None:
            self.metrics.record("delivery", case_id=job["case_id"], message=job["kind"],
                                seconds=round(seconds, 1), attempts=int(job.get("attempts") or 0) + 1)

    def release_clips(self, request_id):
        count = self.outbox.release_overflow(self.chat_id, request_id, is_available=self._case_is_available)
        self._enqueue(f"clips-{self.chat_id}-{request_id}", "clips_response", {"chat_id": self.chat_id,
                      "text": f"VIGIL.AI · {count} evidência(s) liberada(s)." if count else
                      "VIGIL.AI · Nenhuma evidência adicional pronta para enviar."})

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
        if self.review_error:
            counts["review_error"] = self.review_error
        return counts

    def close(self):
        self.stop_event.set()
        self.wakeup.set()
        self.worker.join(timeout=185)
        if self.review_worker is not None:
            self.review_worker.join(timeout=15)
        if self.worker.is_alive():
            LOGGER.error("Fila Telegram não encerrou antes do timeout; entregas pendentes persistem no disco")
            return
        self.outbox.close()
