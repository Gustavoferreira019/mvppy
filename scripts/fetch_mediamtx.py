"""Prepare the verified MediaMTX binary for local VIGIL.AI development."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from integrations.mediamtx_distribution import ensure_mediamtx  # noqa: E402


if __name__ == "__main__":
    binary = ensure_mediamtx(ROOT / "state" / "mediamtx", ROOT / "state")
    print(f"Receptor RTMP verificado: {binary}")
