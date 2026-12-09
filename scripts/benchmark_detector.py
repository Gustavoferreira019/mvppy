"""Benchmark do detector e do pose nesta máquina.

Usa o motor do núcleo (OpenVINO INT8 na CPU, com o PyTorch como reserva);
--comparar mede também o PyTorch, para confirmar a escolha no mini PC.

Objetivo: confirmar no computador da loja (ou num equivalente) quantas câmeras
cabem na meta de CPU da seção 9.1 (carga abaixo de 0,7). Mede o mesmo caminho
do núcleo: Detector.detect com o rastreamento, nas classes da configuração, e
o modelo de pose da regra de mão na mochila/bolsa (pose a cada análise, objetos
com menos frequência).

    python scripts/benchmark_detector.py
    python scripts/benchmark_detector.py --video clipe.mp4 --cameras 4 --fps 5 --cpus 4
    python scripts/benchmark_detector.py --comparar --cpus 4

As chamadas têm uma pausa entre si, como no núcleo (que analisa poucas vezes
por segundo); chamadas seguidas sem pausa podem dar números melhores que o uso
real (foi assim que um teste antigo superestimou o OpenVINO). Sem --video, o script usa um clipe de events/clips ou quadros sintéticos.
"""

import argparse
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TARGET_LOAD = 0.7
PAUSE_SECONDS = 0.1
DEFAULT_CLASSES = ["person", "backpack", "handbag", "suitcase", "bottle", "cup", "laptop", "cell phone"]


def cpu_name():
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    return platform.processor() or "desconhecido"


def load_frames(video, count, size=(1280, 720)):
    import cv2
    import numpy as np

    source = Path(video) if video else next(iter(sorted((ROOT / "events" / "clips").rglob("*.mp4"))), None)
    frames = []
    if source is not None:
        capture = cv2.VideoCapture(str(source))
        total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) or count
        for index in range(count):
            capture.set(cv2.CAP_PROP_POS_FRAMES, index * max(1, total // count))
            ok, frame = capture.read()
            if ok:
                frames.append(frame)
        capture.release()
    if not frames:
        generator = np.random.default_rng(7)
        frames = [generator.integers(0, 255, (size[1], size[0], 3), dtype=np.uint8) for _ in range(count)]
        return frames, "quadros sintéticos"
    return frames, str(source)


def timings(function, frames, warmup=3, pause=PAUSE_SECONDS):
    for frame in frames[:warmup]:
        function(frame)
    times = []
    for frame in frames:
        if pause:
            time.sleep(pause)
        begin = time.perf_counter()
        function(frame)
        times.append(time.perf_counter() - begin)
    times.sort()
    return (round(1000 * statistics.median(times), 1),
            round(1000 * times[min(len(times) - 1, int(0.95 * len(times)))], 1))


def measure(frames, model, imgsz, confidence, classes, pose_model=None, warmup=3, pause=PAUSE_SECONDS,
            backend=None):
    from detector.detector import Detector

    detector = Detector(str(model), confidence, imgsz, classes, backend=backend)
    result = {"backend": detector.backend}
    result["median_ms"], result["p95_ms"] = timings(
        lambda frame: detector.detect(frame, camera_id="benchmark"), frames, warmup, pause)
    if pose_model is not None and Path(pose_model).is_file():
        from detector.pose import PoseEstimator

        pose = PoseEstimator(str(pose_model), confidence, imgsz, backend=backend)
        result["pose_median_ms"], result["pose_p95_ms"] = timings(pose.estimate, frames, warmup, pause)
    return result


def load_factor(median_ms, cameras, fps):
    """Seconds of processing per second of video; 1.0 means the CPU path is full."""
    return round(cameras * fps * median_ms / 1000, 2)


def pilot_load(item, cameras, fps, object_fps):
    """Load with the hand-in-bag rule: pose on every analysis, objects at object_fps."""
    return round(cameras * (fps * item["pose_median_ms"] + object_fps * item["median_ms"]) / 1000, 2)


def describe(load, label):
    if load <= TARGET_LOAD:
        return f"{label}: carga {load:.2f}, dentro da meta de {TARGET_LOAD}."
    if load <= 1.0:
        return f"{label}: carga {load:.2f}, cabe, mas acima da meta de {TARGET_LOAD}."
    return f"{label}: carga {load:.2f}, não dá conta com gente em todas as câmeras ao mesmo tempo."


def verdict(result, cameras, fps, object_fps=2.5):
    lines = [describe(load_factor(result["median_ms"], cameras, fps), "Só o detector")]
    if "pose_median_ms" in result:
        lines.append(describe(pilot_load(result, cameras, fps, object_fps),
                              f"Com a regra de mão na bolsa (pose a {fps:g}/s, objetos a {object_fps:g}/s)"))
        per_camera = fps * result["pose_median_ms"] + object_fps * result["median_ms"]
        lines.append(f"Dentro da meta cabem cerca de {1000 * TARGET_LOAD / max(per_camera, 1e-6):.1f} câmera(s) "
                     "com gente o tempo todo. Câmeras sem ninguém são analisadas 1 vez por segundo, "
                     "então a carga média real fica menor; confirme pelas métricas de desempenho.")
    return "\n".join(lines)


ENGINE_NAMES = {"openvino": "OpenVINO INT8 na CPU", "pytorch": "PyTorch"}


def comparison(results):
    """One line comparing the engines, when both were measured."""
    by_backend = {item["backend"]: item for item in results}
    if set(by_backend) != {"openvino", "pytorch"}:
        return ""
    fast, slow = by_backend["openvino"]["median_ms"], by_backend["pytorch"]["median_ms"]
    if fast <= slow:
        return f"O OpenVINO INT8 foi {slow / max(fast, 1e-6):.1f}x mais rápido que o PyTorch nesta máquina."
    return (f"O PyTorch foi {fast / max(slow, 1e-6):.1f}x mais rápido que o OpenVINO INT8 nesta máquina: "
            "defina VIGILAI_DETECTOR_BACKEND=pytorch no vigilai.env.")


def format_report(report):
    rows = [
        "VIGIL.AI — Benchmark do detector",
        f"Processador: {report['cpu']} · {report['cpus_used']} processador(es) lógico(s) em uso",
        f"Quadros: {report['frames']} de {report['source']} · imgsz {report['imgsz']}",
        f"Cargas para {report['cameras']} câmera(s) a {report['fps']:g} análises/s, com gente o tempo todo.",
        "Carga = segundos de processamento por segundo de vídeo; 1,0 ocupa todo o tempo do núcleo.",
        "Não inclui decodificação, gravação nem reidentificação: a carga real é um pouco maior.",
    ]
    for result in report["results"]:
        rows += ["", f"== {ENGINE_NAMES.get(result['backend'], result['backend'])}",
                 f"Detector: mediana {result['median_ms']:.1f} ms · p95 {result['p95_ms']:.1f} ms"]
        if "pose_median_ms" in result:
            rows.append(f"Pose:     mediana {result['pose_median_ms']:.1f} ms · p95 {result['pose_p95_ms']:.1f} ms")
        rows.append(result["verdict"])
    line = comparison(report["results"])
    if line:
        rows += ["", line]
    return "\n".join(rows) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Mede o detector e o pose do VIGIL.AI nesta máquina.")
    parser.add_argument("--video", type=Path, help="Vídeo de onde tirar os quadros.")
    parser.add_argument("--quadros", type=int, default=40)
    parser.add_argument("--modelo", type=Path, default=ROOT / "models" / "yolov8n.pt")
    parser.add_argument("--pose", type=Path, default=ROOT / "models" / "yolov8n-pose.pt",
                        help="Modelo de pose da regra de mão na bolsa (ignorado se não existir).")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--confianca", type=float, default=0.5)
    parser.add_argument("--cameras", type=int, default=4)
    parser.add_argument("--fps", type=float, default=5.0, help="Análises por segundo por câmera.")
    parser.add_argument("--objetos-fps", type=float, default=2.5,
                        help="Análises/s do detector de objetos com a regra de mão na bolsa.")
    parser.add_argument("--cpus", type=int, help="Limita aos primeiros N processadores lógicos, "
                                                  "para simular um computador menor.")
    parser.add_argument("--comparar", action="store_true",
                        help="Mede também o PyTorch, além do motor padrão (OpenVINO INT8).")
    parser.add_argument("--json", type=Path, help="Também grava o resultado em JSON.")
    args = parser.parse_args(argv)

    os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    import psutil
    cpus_used = psutil.cpu_count()
    if args.cpus:
        psutil.Process().cpu_affinity(list(range(args.cpus)))
        import torch
        torch.set_num_threads(args.cpus)
        cpus_used = args.cpus

    frames, source = load_frames(args.video, args.quadros)
    results = []
    for backend in ([None, "pytorch"] if args.comparar else [None]):
        result = measure(frames, args.modelo, args.imgsz, args.confianca, DEFAULT_CLASSES, pose_model=args.pose,
                         backend=backend)
        if any(item["backend"] == result["backend"] for item in results):
            continue  # the default fell back to PyTorch: nothing else to compare
        result["verdict"] = verdict(result, args.cameras, args.fps, args.objetos_fps)
        results.append(result)
    report = {"cpu": cpu_name(), "cpus_used": cpus_used, "frames": len(frames), "source": source,
              "imgsz": args.imgsz, "cameras": args.cameras, "fps": args.fps, "object_fps": args.objetos_fps,
              "results": results}
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    sys.stdout.write(format_report(report))
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
