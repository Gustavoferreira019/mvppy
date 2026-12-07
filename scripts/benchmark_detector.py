"""Benchmark do detector: compara PyTorch e OpenVINO nesta máquina.

Objetivo: confirmar no computador da loja (ou num equivalente) qual motor deixa
o núcleo mais leve e se as câmeras previstas cabem na meta de CPU da seção 9.1
(carga abaixo de 0,7). Mede o mesmo caminho do núcleo: Detector.detect, com o
rastreamento, nas classes da configuração.

    python scripts/benchmark_detector.py
    python scripts/benchmark_detector.py --video clipe.mp4 --cameras 4 --fps 5 --cpus 4

O conteúdo da imagem muda pouco o tempo de inferência; sem --video, o script
usa um clipe de events/clips ou, se não houver, quadros sintéticos.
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


def measure(backend, frames, model, imgsz, confidence, classes, warmup=3):
    from detector.detector import Detector

    started = time.perf_counter()
    detector = Detector(str(model), confidence, imgsz, classes, backend=backend)
    load_seconds = time.perf_counter() - started
    if detector.backend != backend:
        return {"available": False, "reason": f"modelo {backend} indisponível (usou {detector.backend})"}
    for frame in frames[:warmup]:
        detector.detect(frame, camera_id="aquecimento")
    times = []
    for frame in frames:
        begin = time.perf_counter()
        detector.detect(frame, camera_id="benchmark")
        times.append(time.perf_counter() - begin)
    times.sort()
    return {
        "available": True,
        "load_seconds": round(load_seconds, 2),
        "median_ms": round(1000 * statistics.median(times), 1),
        "p95_ms": round(1000 * times[min(len(times) - 1, int(0.95 * len(times)))], 1),
    }


def load_factor(median_ms, cameras, fps):
    """Seconds of processing per second of video; 1.0 means the CPU path is full."""
    return round(cameras * fps * median_ms / 1000, 2)


def verdict(results, cameras, fps):
    available = {name: item for name, item in results.items() if item.get("available")}
    if not available:
        return "Nenhum motor pôde ser medido."
    best = min(available, key=lambda name: available[name]["median_ms"])
    label = {"openvino": "OpenVINO", "pytorch": "PyTorch"}
    lines = []
    if len(available) == 2:
        other = "pytorch" if best == "openvino" else "openvino"
        ratio = available[other]["median_ms"] / max(available[best]["median_ms"], 1e-6)
        lines.append(f"{label[best]} foi {ratio:.1f}x mais rápido que {label[other]} nesta máquina.")
        lines.append("O padrão (OpenVINO) está correto aqui." if best == "openvino" else
                     "Nesta máquina o PyTorch foi melhor: defina VIGILAI_DETECTOR_BACKEND=pytorch no vigilai.env.")
    load = load_factor(available[best]["median_ms"], cameras, fps)
    if load <= TARGET_LOAD:
        lines.append(f"Com {cameras} câmera(s) a {fps:g} análises/s, a carga estimada é {load:.2f}: dentro da meta de {TARGET_LOAD}.")
    elif load <= 1.0:
        lines.append(f"Com {cameras} câmera(s) a {fps:g} análises/s, a carga estimada é {load:.2f}: "
                     f"cabe, mas acima da meta de {TARGET_LOAD}.")
    else:
        possible = max(available[best]["median_ms"], 1e-6)
        lines.append(f"Com {cameras} câmera(s) a {fps:g} análises/s, a carga estimada é {load:.2f}: não dá conta. "
                     f"No máximo {1000 * TARGET_LOAD / possible:.1f} análises/s no total dentro da meta.")
    return "\n".join(lines)


def format_report(report):
    rows = [
        "VIGIL.AI — Benchmark do detector",
        f"Processador: {report['cpu']} · {report['cpus_used']} processador(es) lógico(s) em uso",
        f"Quadros: {report['frames']} de {report['source']} · imgsz {report['imgsz']}",
        "",
        f"{'Motor':<10}{'mediana':>10}{'p95':>10}{'carga ' + str(report['cameras']) + ' câm. a ' + format(report['fps'], 'g') + '/s':>24}",
    ]
    for name, label in (("pytorch", "PyTorch"), ("openvino", "OpenVINO")):
        item = report["results"][name]
        if not item.get("available"):
            rows.append(f"{label:<10}  {item['reason']}")
            continue
        rows.append(f"{label:<10}{item['median_ms']:>8.1f} ms{item['p95_ms']:>7.1f} ms"
                    f"{load_factor(item['median_ms'], report['cameras'], report['fps']):>24.2f}")
    rows += ["", "Carga = segundos de processamento por segundo de vídeo; 1,0 ocupa todo o tempo do núcleo.",
             "Não inclui decodificação, gravação nem reidentificação: a carga real é um pouco maior.",
             "", report["verdict"]]
    return "\n".join(rows) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compara PyTorch e OpenVINO no detector do VIGIL.AI.")
    parser.add_argument("--video", type=Path, help="Vídeo de onde tirar os quadros.")
    parser.add_argument("--quadros", type=int, default=40)
    parser.add_argument("--modelo", type=Path, default=ROOT / "models" / "yolov8n.pt")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--confianca", type=float, default=0.5)
    parser.add_argument("--cameras", type=int, default=4)
    parser.add_argument("--fps", type=float, default=5.0, help="Análises por segundo por câmera.")
    parser.add_argument("--cpus", type=int, help="Limita aos primeiros N processadores lógicos, "
                                                  "para simular um computador menor.")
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
    results = {backend: measure(backend, frames, args.modelo, args.imgsz, args.confianca, DEFAULT_CLASSES)
               for backend in ("pytorch", "openvino")}
    report = {"cpu": cpu_name(), "cpus_used": cpus_used, "frames": len(frames), "source": source,
              "imgsz": args.imgsz, "cameras": args.cameras, "fps": args.fps, "results": results,
              "verdict": verdict(results, args.cameras, args.fps)}
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    sys.stdout.write(format_report(report))
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
