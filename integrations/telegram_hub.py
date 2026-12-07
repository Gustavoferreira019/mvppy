"""Central Telegram router for installations that share one bot.

Run this service once. Installations authenticate with an installation key;
only this process holds the Telegram bot token and consumes getUpdates.
"""

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from math import isfinite
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests

from .activation_probe import PREFIX, confirm_probe, forget, prepare, proof, send_probe, test_document
from monitoring_activation import revision

from .telegram import CLIPS_COMMAND


LOGGER = logging.getLogger("vigilai.telegram_hub")
CASE_ID = re.compile(r"C-[A-F0-9]{12}\Z")
INSTALLATION_ID = re.compile(r"[A-Za-z0-9_-]{8,24}\Z")
START = re.compile(r"/start(?:@[A-Za-z0-9_]+)?\s+([A-Za-z0-9_-]{16,64})\s*\Z")
REVIEW = re.compile(r"review:([A-Za-z0-9_-]{8,24}):(C-[A-F0-9]{12}):(not_paid|paid|false_alarm)\Z")
DECISION_LABELS = {"not_paid": "Não pago", "paid": "Pago", "false_alarm": "Alarme falso"}
MAX_VIDEO_BYTES = 8 * 1024 * 1024


class HubError(ValueError):
    pass


class TelegramHub:
    def __init__(self, database, token, clients, *, session=None):
        self.token = str(token).strip()
        if not self.token:
            raise HubError("Configure VIGILAI_HUB_BOT_TOKEN")
        self.clients = {str(key): str(value) for key, value in clients.items()}
        if not self.clients or any(not INSTALLATION_ID.fullmatch(key) or len(value) < 32
                                   for key, value in self.clients.items()):
            raise HubError("Configure IDs de instalação válidos e chaves com pelo menos 32 caracteres")
        self.session = session or requests.Session()
        self.lock = threading.RLock()
        Path(database).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(database, check_same_thread=False, timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS installations (
            installation_id TEXT PRIMARY KEY, store_name TEXT NOT NULL,
            chat_id TEXT, chat_title TEXT, linked_at REAL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS enrollments (
            token_hash TEXT PRIMARY KEY, installation_id TEXT NOT NULL, expires_at REAL NOT NULL)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS deliveries (
            installation_id TEXT NOT NULL, case_id TEXT NOT NULL, kind TEXT NOT NULL,
            chat_id TEXT NOT NULL, message_id INTEGER, PRIMARY KEY (installation_id,case_id,kind))""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT, installation_id TEXT NOT NULL,
            case_id TEXT NOT NULL, decision TEXT NOT NULL, actor_id TEXT NOT NULL,
            reviewed_at REAL NOT NULL, UNIQUE (installation_id,case_id))""")
        self.db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        if "reviewer_id" not in {column[1] for column in self.db.execute("PRAGMA table_info(installations)")}:
            self.db.execute("ALTER TABLE installations ADD COLUMN reviewer_id TEXT")
        if "purge_at" not in {column[1] for column in self.db.execute("PRAGMA table_info(deliveries)")}:
            self.db.execute("ALTER TABLE deliveries ADD COLUMN purge_at REAL")
            self.db.execute("UPDATE deliveries SET purge_at=?", (time.time() + 90 * 86400,))
        if "created_at" not in {column[1] for column in self.db.execute("PRAGMA table_info(state)")}:
            self.db.execute("ALTER TABLE state ADD COLUMN created_at REAL")
            self.db.execute("UPDATE state SET created_at=? WHERE key LIKE 'clips:%'", (time.time(),))
        prepare(self.db)
        self.db.commit()
        self.state_directory = Path(database).parent
        self.bot_username = ""

    def authenticate(self, installation_id, key):
        expected = self.clients.get(str(installation_id), "")
        return bool(expected and hmac.compare_digest(expected, str(key)))

    def bot_request(self, method, data=None, files=None, *, timeout=15):
        try:
            response = self.session.post(f"https://api.telegram.org/bot{self.token}/{method}",
                                         data=data or {}, files=files, timeout=timeout)
            payload = response.json()
        except (requests.RequestException, ValueError) as error:
            raise HubError(f"Falha de transporte Telegram ({type(error).__name__})") from None
        if response.status_code != 200 or not payload.get("ok"):
            raise HubError(f"Telegram recusou {method}: HTTP {response.status_code}")
        return payload.get("result")

    def start(self):
        bot = self.bot_request("getMe")
        self.bot_username = str((bot or {}).get("username") or "")
        if not self.bot_username:
            raise HubError("Bot sem username")

    def status(self, installation_id):
        with self.lock:
            row = self.db.execute("SELECT store_name,chat_id,chat_title,linked_at,reviewer_id FROM installations WHERE installation_id=?",
                                  (installation_id,)).fetchone()
            destination = revision([row[3], row[4]]) if row and row[3] and row[4] else ""
            test = proof(self.db, installation_id, destination)
        return {"linked": bool(row and row[1]), "store_name": row[0] if row else "",
                "chat_title": row[2] if row and row[1] else "",
                "binding": str(row[3]) if row and row[3] else "",
                "reviewer_id": row[4] if row and row[1] else "", "activation_test": test}

    def activation_test(self, installation_id):
        document = test_document(self.state_directory)
        with self.lock, self.db:
            row = self.db.execute("SELECT chat_id, reviewer_id, linked_at FROM installations WHERE installation_id=?",
                                  (installation_id,)).fetchone()
            if not row or not all(row):
                raise HubError("Vincule o grupo e indique o responsável pela revisão.")
            chat, reviewer, binding = row
            destination = revision([binding, reviewer])
            if proof(self.db, installation_id, destination) != "confirmed":
                send_probe(self.db, installation_id, destination, chat, reviewer, self.bot_request, document)
        return self.status(installation_id)

    def update_store(self, installation_id, store_name):
        name = " ".join(str(store_name).split())
        if not name or len(name) > 80:
            raise HubError("Nome da loja inválido")
        with self.lock, self.db:
            self.db.execute("INSERT INTO installations (installation_id,store_name) VALUES (?,?) "
                            "ON CONFLICT(installation_id) DO UPDATE SET store_name=excluded.store_name",
                            (installation_id, name))
        return {"store_name": name}

    def enroll(self, installation_id, store_name):
        name = " ".join(str(store_name).split())
        if not name or len(name) > 80:
            raise HubError("Informe o nome da loja no configurador antes de criar o vínculo")
        with self.lock, self.db:
            row = self.db.execute("SELECT chat_id FROM installations WHERE installation_id=?",
                                  (installation_id,)).fetchone()
            if row and row[0]:
                raise HubError("A loja já possui grupo vinculado")
            self.db.execute("INSERT INTO installations (installation_id,store_name) VALUES (?,?) "
                            "ON CONFLICT(installation_id) DO UPDATE SET store_name=excluded.store_name",
                            (installation_id, name))
            self.db.execute("DELETE FROM enrollments WHERE installation_id=? OR expires_at<?",
                            (installation_id, time.time()))
            code = secrets.token_urlsafe(24)
            self.db.execute("INSERT INTO enrollments VALUES (?,?,?)",
                            (hashlib.sha256(code.encode()).hexdigest(), installation_id, time.time() + 3600))
        return {"link": f"https://t.me/{self.bot_username}?startgroup={code}",
                "expires_in_seconds": 3600}

    def unbind(self, installation_id):
        with self.lock, self.db:
            self.db.execute("UPDATE installations SET chat_id=NULL,chat_title=NULL,linked_at=NULL,reviewer_id=NULL "
                            "WHERE installation_id=?", (installation_id,))
            self.db.execute("DELETE FROM enrollments WHERE installation_id=?", (installation_id,))
            forget(self.db, installation_id)

    def handle_message(self, message):
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        command = str(message.get("text") or "").strip()
        if (CLIPS_COMMAND.fullmatch(command) or re.fullmatch(r"/revisor(?:@[A-Za-z0-9_]+)?", command, re.I)):
            return self.handle_group_command(message, command)
        match = START.fullmatch(command)
        if not match or chat.get("type") not in {"group", "supergroup"} or not sender.get("id"):
            return False
        chat_id = str(chat["id"])
        member = self.bot_request("getChatMember", {"chat_id": chat_id, "user_id": sender["id"]})
        if (member or {}).get("status") not in {"creator", "administrator"}:
            return False
        digest = hashlib.sha256(match.group(1).encode()).hexdigest()
        with self.lock, self.db:
            row = self.db.execute("SELECT installation_id,expires_at FROM enrollments WHERE token_hash=?",
                                  (digest,)).fetchone()
            if not row or row[1] < time.time():
                return False
            installation_id = row[0]
            if self.db.execute("SELECT 1 FROM installations WHERE chat_id=?", (chat_id,)).fetchone():
                return False
            self.db.execute("UPDATE installations SET chat_id=?,chat_title=?,linked_at=? "
                            "WHERE installation_id=? AND chat_id IS NULL",
                            (chat_id, str(chat.get("title") or "Grupo privado")[:80], time.time(), installation_id))
            if not self.db.execute("SELECT changes()").fetchone()[0]:
                return False
            self.db.execute("DELETE FROM enrollments WHERE token_hash=?", (digest,))
            store_name = self.db.execute("SELECT store_name FROM installations WHERE installation_id=?",
                                         (installation_id,)).fetchone()[0]
        self.bot_request("sendMessage", {"chat_id": chat_id,
                         "text": f"VIGIL.AI: grupo vinculado à loja {store_name}. Para definir quem revisa, "
                                 f"um administrador deve responder a uma mensagem dessa pessoa com /revisor@{self.bot_username}."})
        LOGGER.info("Grupo Telegram vinculado à instalação %s", installation_id)
        return True

    def handle_group_command(self, message, command):
        chat_id = str((message.get("chat") or {}).get("id") or "")
        sender = message.get("from") or {}
        if not sender.get("id") or sender.get("is_bot"):
            return False
        with self.lock, self.db:
            row = self.db.execute("SELECT installation_id, reviewer_id, linked_at FROM installations WHERE chat_id=?",
                                  (chat_id,)).fetchone()
            if not row:
                return False
            installation_id, reviewer_id, binding = row
            if CLIPS_COMMAND.fullmatch(command):
                if str(sender["id"]) != reviewer_id or not message.get("message_id"):
                    return False
                self.db.execute("INSERT OR IGNORE INTO state (key,value,created_at) VALUES (?,?,?)",
                                (f"clips:{installation_id}:{binding}:{message['message_id']}", "1", time.time()))
                return True
            target = (message.get("reply_to_message") or {}).get("from") or {}
            if not target.get("id") or target.get("is_bot"):
                return False
            administrator = self.bot_request("getChatMember", {"chat_id": chat_id, "user_id": sender["id"]})
            member = self.bot_request("getChatMember", {"chat_id": chat_id, "user_id": target["id"]})
            if administrator.get("status") not in {"creator", "administrator"} or member.get("status") not in {
                    "creator", "administrator", "member"}:
                return False
            self.db.execute("UPDATE installations SET reviewer_id=? WHERE installation_id=?",
                            (str(target["id"]), installation_id))
            if str(target["id"]) != reviewer_id:
                forget(self.db, installation_id)
        self.bot_request("sendMessage", {"chat_id": chat_id, "text": "VIGIL.AI · Conta responsável pela revisão definida."})
        return True

    def clip_requests(self, installation_id):
        binding = self.status(installation_id)["binding"]
        prefix = f"clips:{installation_id}:{binding}:"
        with self.lock:
            return [key[len(prefix):] for (key,) in self.db.execute(
                "SELECT key FROM state WHERE substr(key,1,?)=? AND value='1' ORDER BY rowid LIMIT 100",
                (len(prefix), prefix))]

    def send(self, installation_id, payload):
        kind = str(payload.get("kind") or "")
        case_id = str(payload.get("case_id") or "")
        if kind not in {"alert", "evidence", "unavailable", "camera_offline", "camera_recovered",
                        "pickup_photo", "overflow", "clips_response"}:
            raise HubError("Tipo de mensagem inválido")
        if not CASE_ID.fullmatch(case_id) and kind in {"alert", "evidence", "unavailable", "pickup_photo"}:
            raise HubError("Identificador de caso inválido")
        if len(case_id) > 80:
            raise HubError("Identificador inválido")
        with self.lock:
            now = time.time()
            deadline = payload.get("expires_at")
            if deadline is not None:
                try:
                    deadline = float(deadline)
                except (TypeError, ValueError):
                    raise HubError("Prazo da ocorrência inválido") from None
                if not isfinite(deadline) or deadline <= now:
                    raise HubError("Prazo da ocorrência encerrado")
            chat = self.db.execute("SELECT chat_id,linked_at FROM installations WHERE installation_id=?",
                                   (installation_id,)).fetchone()
            if not chat or not chat[0]:
                raise HubError("Grupo ainda não vinculado")
            chat_id = chat[0]
            if payload.get("binding") != str(chat[1]):
                raise HubError("Vínculo alterado; envio cancelado")
            old = self.db.execute("SELECT message_id FROM deliveries WHERE installation_id=? AND case_id=? AND kind=?",
                                  (installation_id, case_id, kind)).fetchone()
            if old:
                return {"message_id": old[0], "duplicate": True}
            caption = str(payload.get("caption") or "")[:900]
            text = str(payload.get("text") or "")[:4096]
            if kind == "pickup_photo":
                try:
                    photo = base64.b64decode(str(payload.get("photo_b64") or ""), validate=True)
                except (ValueError, binascii.Error):
                    raise HubError("Imagem inválida") from None
                if not photo or len(photo) > 2 * 1024 * 1024:
                    raise HubError("Imagem indisponível ou acima do limite")
                result = self.bot_request("sendPhoto", {"chat_id": chat_id, "caption": caption},
                                          {"photo": ("retirada.jpg", photo, "image/jpeg")})
            elif kind == "evidence":
                try:
                    video = base64.b64decode(str(payload.get("video_b64") or ""), validate=True)
                except (ValueError, binascii.Error):
                    raise HubError("Vídeo inválido") from None
                if not video or len(video) > MAX_VIDEO_BYTES:
                    raise HubError("Clipe indisponível ou acima de 8 MB")
                buttons = [[{"text": label, "callback_data": f"review:{installation_id}:{case_id}:{decision}"}
                            for decision, label in DECISION_LABELS.items()]]
                result = self.bot_request("sendDocument",
                    {"chat_id": chat_id, "caption": caption,
                     "reply_markup": json.dumps({"inline_keyboard": buttons}, ensure_ascii=False)},
                    {"document": (f"{case_id}-evidencia.mp4", video, "video/mp4")}, timeout=180)
            else:
                result = self.bot_request("sendMessage", {"chat_id": chat_id, "text": text})
            message_id = int(result["message_id"])
            with self.db:
                self.db.execute(
                    "INSERT INTO deliveries (installation_id,case_id,kind,chat_id,message_id,purge_at) VALUES (?,?,?,?,?,?)",
                    (installation_id, case_id, kind, chat_id, message_id,
                     now + (90 if CASE_ID.fullmatch(case_id) else 7) * 86400),
                )
            return {"message_id": message_id, "duplicate": False}

    def handle_callback(self, callback):
        match = REVIEW.fullmatch(str(callback.get("data") or ""))
        message = callback.get("message") or {}
        chat_id = str((message.get("chat") or {}).get("id") or "")
        sender_id = str((callback.get("from") or {}).get("id") or "")
        if str(callback.get("data") or "").startswith(PREFIX):
            answer = "Grupo sem vínculo para o teste."
            with self.lock, self.db:
                row = self.db.execute("SELECT installation_id, linked_at, reviewer_id FROM installations "
                                      "WHERE chat_id=?", (chat_id,)).fetchone()
                if row and row[1] and row[2]:
                    answer = confirm_probe(self.db, row[0], revision([row[1], row[2]]), callback)
            if callback.get("id"):
                self.bot_request("answerCallbackQuery", {"callback_query_id": callback["id"], "text": answer})
            return
        answer = "Caso ou grupo não reconhecido."
        if match and chat_id and sender_id:
            installation_id, case_id, decision = match.groups()
            with self.lock:
                row = self.db.execute("SELECT d.message_id,i.reviewer_id FROM deliveries d JOIN installations i "
                    "ON i.installation_id=d.installation_id WHERE d.installation_id=? "
                    "AND d.case_id=? AND d.kind='evidence' AND d.chat_id=? AND i.chat_id=?",
                    (installation_id, case_id, chat_id, chat_id)).fetchone()
                if row and row[0] == message.get("message_id"):
                    member = self.bot_request("getChatMember", {"chat_id": chat_id,
                                                                 "user_id": sender_id})
                    if sender_id == row[1] and (member or {}).get("status") in {"member", "administrator", "creator"}:
                        with self.db:
                            cursor = self.db.execute("INSERT OR IGNORE INTO reviews "
                                "(installation_id,case_id,decision,actor_id,reviewed_at) VALUES (?,?,?,?,?)",
                                (installation_id, case_id, decision, sender_id, time.time()))
                        answer = "Caso classificado." if cursor.rowcount else "Caso já classificado."
                        if cursor.rowcount:
                            base = str(message.get("caption") or "VIGIL.AI · " + case_id)
                            stamp = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
                            self.bot_request("editMessageCaption", {"chat_id": chat_id,
                                "message_id": row[0], "caption": (base + "\nRevisão: " + DECISION_LABELS[decision] + " · " + stamp)[:1024],
                                "reply_markup": json.dumps({"inline_keyboard": []})})
                    else:
                        answer = "Apenas a conta responsável pela revisão pode classificar."
        if callback.get("id"):
            self.bot_request("answerCallbackQuery", {"callback_query_id": callback["id"], "text": answer})
        return answer

    def reviews(self, installation_id, after):
        with self.lock:
            rows = self.db.execute("SELECT id,case_id,decision,actor_id,reviewed_at FROM reviews "
                                   "WHERE installation_id=? AND id>? ORDER BY id LIMIT 100",
                                   (installation_id, after)).fetchall()
        return [dict(zip(("id", "case_id", "decision", "actor_id", "reviewed_at"), row)) for row in rows]

    def poll_once(self):
        self.prune_metadata()
        with self.lock:
            row = self.db.execute("SELECT value FROM state WHERE key='offset'").fetchone()
            offset = int(row[0]) if row else 0
        updates = self.bot_request("getUpdates", {"offset": offset, "timeout": 5,
            "allowed_updates": json.dumps(["message", "callback_query"])}, timeout=12) or []
        for update in updates:
            try:
                if update.get("message"):
                    self.handle_message(update["message"])
                elif update.get("callback_query"):
                    self.handle_callback(update["callback_query"])
            except Exception:
                LOGGER.exception("Falha ao processar atualização Telegram %s", update.get("update_id"))
            with self.lock, self.db:
                self.db.execute("INSERT INTO state (key,value) VALUES ('offset',?) ON CONFLICT(key) "
                                "DO UPDATE SET value=excluded.value", (str(int(update["update_id"]) + 1),))

    def prune_metadata(self, now=None):
        now = time.time() if now is None else now
        with self.lock, self.db:
            self.db.execute("DELETE FROM deliveries WHERE purge_at<=?", (now,))
            self.db.execute("DELETE FROM reviews WHERE reviewed_at<=? OR NOT EXISTS "
                            "(SELECT 1 FROM deliveries d WHERE d.installation_id=reviews.installation_id "
                            "AND d.case_id=reviews.case_id AND d.kind='evidence')", (now - 90 * 86400,))
            self.db.execute("DELETE FROM state WHERE key LIKE 'clips:%' AND created_at<=?", (now - 86400,))
            self.db.execute("DELETE FROM enrollments WHERE expires_at<=?", (now,))

    def close(self):
        with self.lock:
            self.db.close()


def handler_class(hub):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            LOGGER.info("HTTP %s", args[1] if len(args) > 1 else "request")

        def respond(self, payload, status=200):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def authorized(self):
            installation_id = self.headers.get("X-Vigilai-Installation", "")
            if not hub.authenticate(installation_id, self.headers.get("X-Vigilai-Key", "")):
                self.respond({"error": "Instalação não autorizada"}, 403)
                return None
            return installation_id

        def do_GET(self):
            installation_id = self.authorized()
            if not installation_id:
                return
            parsed = urlsplit(self.path)
            if parsed.path == "/v1/status":
                return self.respond(hub.status(installation_id))
            if parsed.path == "/v1/reviews":
                try:
                    after = max(0, int(parse_qs(parsed.query).get("after", ["0"])[0]))
                except ValueError:
                    return self.respond({"error": "Cursor inválido"}, 400)
                return self.respond({"reviews": hub.reviews(installation_id, after)})
            if parsed.path == "/v1/clip-requests":
                return self.respond({"requests": hub.clip_requests(installation_id)})
            return self.respond({"error": "Rota inexistente"}, 404)

        def do_POST(self):
            installation_id = self.authorized()
            if not installation_id:
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 12 * 1024 * 1024:
                return self.respond({"error": "Corpo inválido ou muito grande"}, 413)
            try:
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError()
                if self.path == "/v1/enroll":
                    result = hub.enroll(installation_id, data.get("store_name"))
                elif self.path == "/v1/send":
                    result = hub.send(installation_id, data)
                elif self.path == "/v1/store-name":
                    result = hub.update_store(installation_id, data.get("store_name"))
                elif self.path == "/v1/activation-test":
                    result = hub.activation_test(installation_id)
                elif self.path == "/v1/clip-ack":
                    with hub.lock, hub.db:
                        binding = hub.status(installation_id)["binding"]
                        if data.get("binding") != binding:
                            raise HubError("Vínculo alterado")
                        hub.db.execute("UPDATE state SET value='0' WHERE key=?", (
                            f"clips:{installation_id}:{binding}:{int(data['request_id'])}",))
                    result = {"status": "acknowledged"}
                elif self.path == "/v1/unbind":
                    hub.unbind(installation_id)
                    result = {"status": "unbound"}
                else:
                    return self.respond({"error": "Rota inexistente"}, 404)
                return self.respond(result)
            except (HubError, ValueError, KeyError) as error:
                return self.respond({"error": str(error)}, 400)

    return Handler


def serve(hub, host="127.0.0.1", port=8770):
    server = ThreadingHTTPServer((host, port), handler_class(hub))
    stop = threading.Event()
    def poll():
        while not stop.is_set():
            try:
                hub.poll_once()
            except Exception:
                LOGGER.exception("Consulta ao Telegram falhou")
                stop.wait(5)
    worker = threading.Thread(target=poll, daemon=True, name="vigilai-hub-updates")
    worker.start()
    try:
        server.serve_forever()
    finally:
        stop.set()
        server.server_close()
        worker.join(timeout=15)
        hub.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    clients_path = os.environ.get("VIGILAI_HUB_CLIENTS_FILE", "")
    if not clients_path:
        raise SystemExit("Defina VIGILAI_HUB_CLIENTS_FILE com JSON de instalação_id:chave")
    clients = json.loads(Path(clients_path).read_text(encoding="utf-8"))
    hub = TelegramHub(os.environ.get("VIGILAI_HUB_DATABASE", "state/telegram-hub.sqlite3"),
                      os.environ.get("VIGILAI_HUB_BOT_TOKEN", ""), clients)
    hub.start()
    serve(hub, os.environ.get("VIGILAI_HUB_HOST", "127.0.0.1"),
          int(os.environ.get("VIGILAI_HUB_PORT", "8770")))
