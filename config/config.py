import os
from pathlib import Path
from uuid import uuid4

import yaml


def ensure_config(path):
    """Initialize a fresh installation without overwriting saved settings."""
    target = Path(path)
    if target.exists():
        return
    template = target.with_name("config.template.yaml")
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    temporary.write_bytes(template.read_bytes())
    try:
        try:
            os.link(temporary, target)
        except FileExistsError:
            pass  # Another process initialized the same installation first.
        except OSError:
            # Some Windows drives do not support hard links. On Windows,
            # rename is atomic and refuses to overwrite an existing target.
            if os.name != "nt":
                raise
            try:
                os.rename(temporary, target)
            except FileExistsError:
                pass
    finally:
        temporary.unlink(missing_ok=True)

def load_config(path: str = "config.yaml") -> dict:
    ensure_config(path)
    with open(path, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file)
    if not isinstance(config, dict):
        raise ValueError("A configuração deve ser um objeto YAML")
    return config
