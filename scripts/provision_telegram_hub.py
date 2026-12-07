"""Provision one installation for the shared Telegram hub (operator only)."""

import argparse
import json
from pathlib import Path
import re
import secrets


def main():
    parser = argparse.ArgumentParser(description="Cria credenciais para uma instalação do hub Telegram")
    parser.add_argument("--id", required=True, help="Identificador estável, 8 a 24 letras, números, _ ou -")
    parser.add_argument("--clients", default="state/telegram-hub-clients.json")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,24}", args.id):
        parser.error("--id inválido")
    path = Path(args.clients)
    path.parent.mkdir(parents=True, exist_ok=True)
    clients = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if args.id in clients:
        parser.error("Instalação já provisionada; não sobrescreva a chave existente")
    key = secrets.token_urlsafe(32)
    clients[args.id] = key
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(clients, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    print(f"VIGILAI_HUB_INSTALLATION_ID={args.id}")
    print(f"VIGILAI_HUB_INSTALLATION_KEY={key}")
    print(f"Credencial adicionada em {path}. Guarde as duas variáveis em segredo na instalação.")


if __name__ == "__main__":
    main()
