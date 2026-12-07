"""One-installation Telegram group pairing for the local configurator."""

import os
import json
import re
import secrets
import time
from threading import RLock

import requests


TOKEN_ENV = "VIGILAI_TELEGRAM_BOT_TOKEN"
PAIR_TTL_SECONDS = 300
COMMAND = re.compile(r"^/vincular(?:@[A-Za-z0-9_]+)?\s+([A-Za-z0-9_-]+)\s*$", re.I)


class TelegramPairingError(ValueError):
    pass


class TelegramPairing:
    def __init__(self):
        self.lock = RLock()
        self.code = None
        self.created_at = 0

    @staticmethod
    def token():
        return os.environ.get(TOKEN_ENV, "").strip()

    def request(self, method, data=None, files=None, *, token_env=TOKEN_ENV):
        token = self.token() if token_env == TOKEN_ENV else os.environ.get(token_env, "").strip()
        if not token:
            raise TelegramPairingError(f"Defina {token_env} antes de iniciar o VIGIL.AI.")
        try:
            options = {"files": files} if files is not None else {}
            response = requests.post(
                f"https://api.telegram.org/bot{token}/{method}",
                data=data or {}, timeout=12, **options,
            )
            payload = response.json()
        except (requests.RequestException, ValueError):
            # The request URL contains the bot token; never surface its exception.
            raise TelegramPairingError("Não foi possível consultar o Telegram. Verifique a internet e o token.") from None
        if response.status_code != 200 or not payload.get("ok"):
            raise TelegramPairingError(
                f"Telegram recusou {method} (HTTP {response.status_code}). "
                "Verifique o bot e se ele não usa webhook em outro serviço."
            )
        return payload.get("result")

    def start(self):
        bot = self.request("getMe")
        username = str((bot or {}).get("username", "")).strip()
        if not username:
            raise TelegramPairingError("O bot não retornou um nome de usuário válido.")
        with self.lock:
            self.code = secrets.token_urlsafe(12)
            self.created_at = time.time()
            return {"command": f"/vincular@{username} {self.code}", "bot_username": username,
                    "expires_in_seconds": PAIR_TTL_SECONDS}

    def check(self):
        with self.lock:
            if not self.code or time.time() - self.created_at > PAIR_TTL_SECONDS:
                self.code = None
                raise TelegramPairingError("O código expirou. Gere outro código no painel.")
            code, created_at = self.code, self.created_at
        # A dedicated bot belongs to this installation. Read only recent updates;
        # a private chat or an old command cannot bind a customer group.
        updates = self.request("getUpdates", {"offset": -100, "limit": 100, "timeout": 0,
                                              "allowed_updates": json.dumps(["message"])})
        for update in reversed(updates or []):
            message = update.get("message") or update.get("channel_post") or {}
            chat = message.get("chat") or {}
            if chat.get("type") not in ("group", "supergroup"):
                continue
            match = COMMAND.fullmatch(str(message.get("text", "")).strip())
            if not match or not secrets.compare_digest(match.group(1), code):
                continue
            if float(message.get("date", 0)) < created_at - 2:
                continue
            sender = message.get("from") or {}
            reviewer_id = sender.get("id")
            if not isinstance(reviewer_id, int) or reviewer_id <= 0 or sender.get("is_bot"):
                raise TelegramPairingError("Peça à pessoa responsável que envie o comando no grupo.")
            with self.lock:
                if self.code != code:
                    raise TelegramPairingError("O código já foi utilizado. Gere outro código.")
                self.code = None
            return {"chat_id": str(chat["id"]), "title": str(chat.get("title") or "Grupo privado"),
                    "reviewer_id": str(reviewer_id),
                    "reviewer_name": str(sender.get("first_name") or sender.get("username") or "Responsável")[:80]}
        return None
