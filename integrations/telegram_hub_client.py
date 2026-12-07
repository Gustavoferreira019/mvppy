"""Installation-side transport for a shared, centrally hosted Telegram bot."""

import base64
import json
import logging
import os
from pathlib import Path
from threading import Event, Thread

import requests

from .outbox import NotificationOutbox
from .telegram import DeliveryError, MAX_DOCUMENT_BYTES, TelegramNotifier
from recording.review import case_path, review_case


LOGGER = logging.getLogger("vigilai.telegram_hub_client")


class HubClient:
    def __init__(self, url=None, installation_id=None, key=None):
        self.url = str(url if url is not None else os.environ.get("VIGILAI_HUB_URL", "")).rstrip("/")
        self.installation_id = str(installation_id if installation_id is not None else
                                   os.environ.get("VIGILAI_HUB_INSTALLATION_ID", ""))
        self.key = str(key if key is not None else os.environ.get("VIGILAI_HUB_INSTALLATION_KEY", ""))
        if not self.url or not self.installation_id or not self.key:
            raise ValueError("Configure VIGILAI_HUB_URL, VIGILAI_HUB_INSTALLATION_ID e VIGILAI_HUB_INSTALLATION_KEY")
        if not (self.url.startswith("https://") or self.url.startswith("http://127.0.0.1:") or
                self.url.startswith("http://localhost:")):
            raise ValueError("O serviço central exige HTTPS fora da máquina local")

    def request(self, method, path, payload=None, *, timeout=15):
        try:
            response = requests.request(method, self.url + path, json=payload,
                headers={"X-Vigilai-Installation": self.installation_id,
                         "X-Vigilai-Key": self.key}, timeout=timeout)
            result = response.json()
        except (requests.RequestException, ValueError) as error:
            raise DeliveryError(f"Serviço Telegram indisponível ({type(error).__name__})") from None
        if response.status_code != 200:
            error = str(result.get("error") or "Requisição recusada") if isinstance(result, dict) else "Requisição recusada"
            raise DeliveryError(error, retryable=response.status_code >= 500 or response.status_code == 429)
        return result


class HubTelegramNotifier(TelegramNotifier):
    """Uses the existing local outbox; a single hub owns the bot and callbacks."""

    def __init__(self, *, outbox_path, config_path, store_name, review_directory, client=None,
                 delivery_allowed=None):
        self.client = client or HubClient()
        self.chat_id = ""
        self.store_name = str(store_name).strip()[:80]
        self.config_path = Path(config_path)
        self.review_directory = Path(review_directory)
        self.reviewer_id = ""  # The hub adds buttons for current group members.
        self.outbox = NotificationOutbox(outbox_path)
        self.binding_key = f"hub_binding:{self.client.installation_id}"
        self.chat_id = self.outbox.state_value(self.binding_key)
        self.activation_status = {}
        self.delivery_allowed = delivery_allowed
        self.stop_event = Event()
        self.wakeup = Event()
        self.worker_error = None
        self.review_error = None
        self.worker = Thread(target=self._run, daemon=True, name="vigilai-hub-delivery")
        self.review_worker = Thread(target=self._review_loop, daemon=True, name="vigilai-hub-reviews")
        self.worker.start()
        self.review_worker.start()

    def _enqueue(self, case_id, kind, payload, file_path=None):
        if payload.get("chat_id"):
            super()._enqueue(case_id, kind, payload, file_path)

    def case_destination(self, case):
        return case.get("telegram_binding", "")

    def unavailable(self, case_id, reason):
        self._enqueue(case_id, "unavailable", {
            "chat_id": self.outbox.case_destination(case_id),
            "text": f"VIGIL.AI · {case_id}\n{reason}",
        })

    def _deliver(self, job):
        if job.get("key") and self.outbox.is_cancelled(job["key"]):
            return None
        deadline = self._require_live_case(job["case_id"])
        data = json.loads(job["payload"])
        binding = data.get("chat_id")
        if not binding:
            raise DeliveryError("Envio sem vínculo registrado", retryable=False)
        payload = {"kind": job["kind"], "case_id": job["case_id"], "binding": binding}
        if job["kind"] == "pickup_photo":
            path = Path(job["file_path"])
            try:
                payload["photo_b64"] = base64.b64encode(path.read_bytes()).decode("ascii")
            except OSError:
                raise DeliveryError("Imagem de retirada indisponível", retryable=False) from None
            payload["caption"] = data.get("caption", "")
        elif job["kind"] == "evidence":
            path = Path(job["file_path"])
            try:
                if path.stat().st_size > MAX_DOCUMENT_BYTES:
                    payload["kind"] = "unavailable"
                    payload["text"] = str(data.get("caption") or "") + "\nClipe acima de 8 MB; consulte o painel local."
                else:
                    payload["caption"] = data.get("caption", "")
                    payload["video_b64"] = base64.b64encode(path.read_bytes()).decode("ascii")
            except OSError:
                raise DeliveryError("Arquivo de evidência indisponível") from None
        else:
            payload["text"] = data.get("text", "")
        if deadline is not None:
            payload["expires_at"] = self._require_live_case(job["case_id"])
        result = self.client.request("POST", "/v1/send", payload,
                                     timeout=190 if job["kind"] == "evidence" else 20)
        return result.get("message_id")

    def _review_loop(self):
        key = f"hub_review_offset:{self.client.installation_id}"
        while not self.stop_event.is_set():
            try:
                status = self.client.request("GET", "/v1/status", timeout=5)
                binding = status.get("binding") or ""
                if binding != self.chat_id:
                    self.outbox.set_state_value(self.binding_key, binding)
                    self.chat_id = binding
                self.activation_status = status
                if not self.chat_id:
                    self.stop_event.wait(5)
                    continue
                requests_result = self.client.request("GET", "/v1/clip-requests", timeout=5)
                for request_id in requests_result.get("requests", []):
                    self.release_clips(request_id)
                    self.client.request("POST", "/v1/clip-ack", {
                        "binding": self.chat_id, "request_id": request_id,
                    }, timeout=5)
                offset = int(self.outbox.state_value(key, "0"))
                result = self.client.request("GET", f"/v1/reviews?after={offset}", timeout=15)
                for item in result.get("reviews") or []:
                    case_id = str(item.get("case_id") or "")
                    path = case_path(self.review_directory, case_id)
                    if path.is_file():
                        try:
                            review_case(self.review_directory, case_id, item["decision"], "",
                                        source="telegram", actor_id=item.get("actor_id"),
                                        allow_change=False)
                        except FileNotFoundError:
                            LOGGER.info("Revisão ignorada para ocorrência vencida ou excluída %s", case_id)
                    else:
                        LOGGER.warning("Revisão %s recebida sem caso local", case_id)
                    self.outbox.set_state_value(key, int(item["id"]))
                self.review_error = None
            except Exception as error:
                self.review_error = type(error).__name__
                LOGGER.warning("Consulta de revisões do serviço Telegram falhou: %s", type(error).__name__)
            self.stop_event.wait(5)
