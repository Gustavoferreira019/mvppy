"""Gera os modelos INT8 (quantizados) para OpenVINO a partir dos .pt.

O núcleo usa esses modelos por padrão, na CPU (ver detector/detector.py). Os
pesos são os mesmos, quantizados para INT8: as contas usam números menores,
que o processador calcula mais rápido. A pasta gerada, ao lado do .pt, é
ignorada pelo Git; a build a gera de novo para o instalador.

    python scripts/exportar_openvino.py                         # yolov8n e yolov8n-pose
    python scripts/exportar_openvino.py --modelo models/yolov8n.pt --imgsz 640

A quantização precisa de imagens de calibração. O script usa o COCO128 (128
fotos públicas do COCO, o padrão do Ultralytics para INT8), baixado uma vez e
conferido por SHA256, só as imagens, sem anotações. A ferramenta de quantização
(NNCF) é instalada em state/, fora do ambiente do projeto, com as versões de
scripts/requirements-int8.txt.
"""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile


ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state"
NNCF_REQUIREMENTS = ROOT / "scripts" / "requirements-int8.txt"
COCO128_URL = "https://github.com/ultralytics/assets/releases/download/v0.0.0/coco128.zip"
COCO128_SHA256 = "61e5e3028863d8ffc3b81d6a514603954889f0edd5e4b44c4ce60b2da99aeb8e"
CALIBRATION = STATE / "calibracao"
DEFAULT_MODELS = (ROOT / "models" / "yolov8n.pt", ROOT / "models" / "yolov8n-pose.pt")
COCO_KEYPOINT_FLIP = [0, 2, 1, 4, 3, 6, 5, 8, 7, 10, 9, 12, 11, 14, 13, 16, 15]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def nncf_dir() -> Path:
    version = next((line.split("==", 1)[1].strip() for line in NNCF_REQUIREMENTS.read_text(encoding="utf-8").splitlines()
                    if line.startswith("nncf==")), "x")
    return STATE / f"nncf-{version}"


def ensure_nncf() -> None:
    """Make NNCF importable without installing it into the project's venv.

    The folder goes after the venv on sys.path, so numpy and the other shared
    packages keep the versions of requirements.txt.
    """
    target = nncf_dir()
    if not (target / "nncf").is_dir():
        print(f"Instalando a ferramenta de quantização em {target.relative_to(ROOT)}...")
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q",
                        "--no-deps", "--target", str(target), "-r", str(NNCF_REQUIREMENTS)], check=True)
    if str(target) not in sys.path:
        sys.path.append(str(target))
    import nncf  # noqa: F401  (fails here, with a clear traceback, if the install is broken)


def calibration_images() -> Path:
    """Return a folder laid out as images/val with no labels (all images are 'backgrounds').

    Without labels the same images calibrate the detector and the pose model;
    COCO128's detection labels have no keypoints and the pose loader would
    discard almost every image as corrupt.
    """
    images = CALIBRATION / "images" / "val"
    if images.is_dir() and len(list(images.glob("*.jpg"))) >= 100:
        return CALIBRATION
    archive = STATE / "coco128.zip"
    if not archive.is_file() or sha256(archive) != COCO128_SHA256:
        print("Baixando as imagens de calibração (COCO128)...")
        STATE.mkdir(parents=True, exist_ok=True)
        temporary = archive.with_suffix(".tmp")
        with urllib.request.urlopen(COCO128_URL, timeout=120) as source, temporary.open("wb") as output:
            shutil.copyfileobj(source, output)
        if sha256(temporary) != COCO128_SHA256:
            temporary.unlink()
            raise RuntimeError("O arquivo de calibração baixado não confere com o SHA256 esperado")
        temporary.replace(archive)
    shutil.rmtree(CALIBRATION, ignore_errors=True)
    images.mkdir(parents=True)
    (CALIBRATION / "labels" / "val").mkdir(parents=True)
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.namelist():
            if member.startswith("coco128/images/") and member.endswith(".jpg"):
                (images / Path(member).name).write_bytes(bundle.read(member))
    return CALIBRATION


def data_yaml(calibration: Path, task: str, folder: Path) -> Path:
    path = folder / f"calibracao-{task}.yaml"
    lines = [f"path: {calibration.as_posix()}", "train: images/val", "val: images/val"]
    if task == "pose":
        lines += ["kpt_shape: [17, 3]", f"flip_idx: {COCO_KEYPOINT_FLIP}", "names:", "  0: person"]
    else:
        lines += ["names:"] + [f"  {index}: classe{index}" for index in range(80)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def export_int8(model: Path, imgsz: int = 640, destination: Path | None = None) -> Path:
    """Export ``model`` to INT8 OpenVINO and return the ``<nome>_int8_openvino_model`` folder."""
    os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    ensure_nncf()
    calibration = calibration_images()
    from ultralytics import YOLO

    model = Path(model).resolve()
    if not model.is_file():
        raise FileNotFoundError(f"Modelo não encontrado: {model}")
    destination = Path(destination).resolve() if destination else model.parent
    target = destination / f"{model.stem}_int8_openvino_model"
    # Export a copy in a temporary folder so a failure never leaves a broken
    # model where the core would pick it up.
    with tempfile.TemporaryDirectory(prefix="vigilai-int8-") as work:
        copy = Path(work) / model.name
        shutil.copy2(model, copy)
        yolo = YOLO(str(copy))
        data = data_yaml(calibration, yolo.task, Path(work))
        exported = Path(yolo.export(format="openvino", imgsz=imgsz, int8=True, data=str(data), fraction=1.0,
                                    dynamic=False, verbose=False))
        if not (exported / "metadata.yaml").is_file() or not any(exported.glob("*.xml")):
            raise RuntimeError(f"A exportação não gerou um modelo OpenVINO válido em {exported}")
        if target.exists():
            shutil.rmtree(target)
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copytree(exported, target)
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Gera os modelos INT8 para OpenVINO.")
    parser.add_argument("--modelo", type=Path, action="append",
                        help="Modelo .pt (pode repetir). Padrão: yolov8n e yolov8n-pose.")
    parser.add_argument("--imgsz", type=int, default=640,
                        help="Tamanho de entrada; precisa ser igual a detector.imgsz da configuração.")
    parser.add_argument("--destino", type=Path, help="Pasta onde gravar (padrão: ao lado do modelo).")
    args = parser.parse_args(argv)
    try:
        for model in args.modelo or DEFAULT_MODELS:
            print(f"Modelo INT8 gravado em {export_int8(model, args.imgsz, args.destino)}")
    except Exception as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
