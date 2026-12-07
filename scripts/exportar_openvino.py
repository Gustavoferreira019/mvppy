"""Converte o modelo de detecção (.pt) para OpenVINO.

O núcleo usa o OpenVINO por padrão (ver detector/detector.py). Os pesos são os
mesmos; só muda o motor que os executa. A pasta gerada, ao lado do .pt, é
ignorada pelo Git: a build a gera de novo para o instalador.

    python scripts/exportar_openvino.py                      # models/yolov8n.pt
    python scripts/exportar_openvino.py --modelo outro.pt --imgsz 640
"""

import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile


ROOT = Path(__file__).resolve().parent.parent


def export_openvino(model: Path, imgsz: int = 640, destination: Path | None = None) -> Path:
    """Export ``model`` and return the ``<nome>_openvino_model`` folder."""
    # Never let Ultralytics install packages on its own during a build.
    os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    from ultralytics import YOLO

    model = Path(model).resolve()
    if not model.is_file():
        raise FileNotFoundError(f"Modelo não encontrado: {model}")
    destination = Path(destination).resolve() if destination else model.parent
    target = destination / f"{model.stem}_openvino_model"
    # Export a copy in a temporary folder so a failure never leaves a broken
    # model where the core would pick it up.
    with tempfile.TemporaryDirectory(prefix="vigilai-openvino-") as work:
        copy = Path(work) / model.name
        shutil.copy2(model, copy)
        exported = Path(YOLO(str(copy)).export(format="openvino", imgsz=imgsz, half=False,
                                               dynamic=False, verbose=False))
        if not (exported / "metadata.yaml").is_file() or not any(exported.glob("*.xml")):
            raise RuntimeError(f"A exportação não gerou um modelo OpenVINO válido em {exported}")
        if target.exists():
            shutil.rmtree(target)
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copytree(exported, target)
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Converte o modelo de detecção para OpenVINO.")
    parser.add_argument("--modelo", type=Path, default=ROOT / "models" / "yolov8n.pt")
    parser.add_argument("--imgsz", type=int, default=640,
                        help="Tamanho de entrada; precisa ser igual a detector.imgsz da configuração.")
    parser.add_argument("--destino", type=Path, help="Pasta onde gravar (padrão: ao lado do modelo).")
    args = parser.parse_args(argv)
    try:
        target = export_openvino(args.modelo, args.imgsz, args.destino)
    except Exception as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 1
    print(f"Modelo OpenVINO gravado em {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
