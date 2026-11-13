"""Prepare a restricted MediaMTX RTMP endpoint for a camera that publishes video.

This creates configuration only. Install and run MediaMTX separately on the
machine that receives the camera's stream.
"""

from __future__ import annotations

import argparse
import ipaddress
import secrets
from pathlib import Path

import yaml


def build_config(stream_key: str, read_ips: list[str]) -> dict:
    if not stream_key or not all(character in "0123456789abcdef" for character in stream_key.lower()):
        raise ValueError("A chave do stream deve conter apenas caracteres hexadecimais.")
    if len(stream_key) < 32:
        raise ValueError("A chave do stream deve conter pelo menos 32 caracteres.")
    for address in read_ips:
        ipaddress.ip_network(address, strict=False)
    path = f"live/{stream_key}"
    return {
        "rtsp": False,
        "hls": False,
        "webrtc": False,
        "srt": False,
        "rtmp": True,
        "rtmpAddress": ":1935",
        "authMethod": "internal",
        "authInternalUsers": [
            {"user": "any", "ips": [], "permissions": [{"action": "publish", "path": path}]},
            {"user": "any", "ips": read_ips, "permissions": [{"action": "read", "path": path}]},
        ],
        "paths": {path: {"source": "publisher"}},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("state/mediamtx.yml"))
    parser.add_argument("--read-ip", action="append", default=["127.0.0.1", "::1"],
                        help="IP/CIDR autorizado a ler o stream; pode ser repetido")
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"{args.output} já existe. Preserve a chave atual; escolha outro caminho se necessário.")
    key = secrets.token_hex(24)
    config = build_config(key, args.read_ip)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)
    print(f"Configuração gerada em {args.output}")
    print(f"Publique da câmera em rtmp://<IP_DO_SERVIDOR>:1935/live/{key}")
    print(f"Cadastre no VIGIL.AI a URL de leitura rtmp://127.0.0.1:1935/live/{key}")
    print("Execute o MediaMTX com este arquivo de configuração. Guarde a chave em sigilo.")


if __name__ == "__main__":
    main()
