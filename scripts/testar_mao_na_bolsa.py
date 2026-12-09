"""Testa a regra "mão na mochila/bolsa" em vídeos, pelo mesmo código do núcleo.

Objetivo: conferir em vídeos gravados (cenas encenadas na loja piloto ou um
conjunto público) se a regra dispara onde deve e quanto tempo cada análise leva.
Passa por PoseEstimator, Detector (rastreamento incluso) e HandInBagDetector,
com o detector de objetos na frequência configurada.

    python scripts/testar_mao_na_bolsa.py pasta_ou_video [...] --fps 5 --objetos-fps 2.5

Sem áreas desenhadas, a exigência de passar pela área Produtos fica desligada.
Se o caminho tiver uma pasta "Shoplifting"/"furto" ou "Normal", o resultado
esperado aparece ao lado e o resumo conta acertos.
"""

import argparse
import os
from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
VIDEO_EXTENSIONS = {".mp4", ".avi", ".mkv", ".mov"}


def expected_of(path):
    for part in (piece.casefold() for piece in Path(path).parts):
        if "shoplift" in part or "furto" in part:
            return True
        if part == "normal" or part.startswith("normal"):
            return False
    return None


def list_videos(paths):
    videos = []
    for value in paths:
        path = Path(value)
        if path.is_dir():
            videos.extend(sorted(item for item in path.rglob("*") if item.suffix.casefold() in VIDEO_EXTENSIONS))
        elif path.is_file():
            videos.append(path)
    return videos


def analyse(video, detector, pose, rule_factory, fps, object_fps):
    import cv2

    capture = cv2.VideoCapture(str(video))
    native = capture.get(cv2.CAP_PROP_FPS) or 30.0
    step = 1.0 / fps
    object_interval = 1.0 / object_fps
    detector.reset_camera("teste")
    rule = rule_factory()
    next_at, last_objects, index = 0.0, float("-inf"), 0
    facts, times = [], []
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        moment = index / native
        index += 1
        if moment + 1e-6 < next_at:
            continue
        next_at += step
        started = time.perf_counter()
        run_objects = moment - last_objects >= 0.9 * object_interval
        detections = detector.detect(frame, camera_id="teste", people=pose.estimate(frame), run_objects=run_objects)
        if run_objects:
            last_objects = moment
        associations = {item.track_id: SimpleNamespace(visit_id=f"T{item.track_id}", status="matched")
                        for item in detections if item.label == "person"}
        facts += rule.process("teste", detections, associations, [], frame.shape, moment,
                              bags=detector.last_raw_objects("teste"))
        times.append(time.perf_counter() - started)
    capture.release()
    return facts, times, index / native


def main(argv=None):
    parser = argparse.ArgumentParser(description="Testa a regra de mão na mochila/bolsa em vídeos.")
    parser.add_argument("caminhos", nargs="+", help="Vídeos ou pastas com vídeos.")
    parser.add_argument("--fps", type=float, default=5.0, help="Análises por segundo (pose).")
    parser.add_argument("--objetos-fps", type=float, default=2.5, help="Análises por segundo do detector de objetos.")
    parser.add_argument("--modelo", type=Path, default=ROOT / "models" / "yolov8n.pt")
    parser.add_argument("--pose", type=Path, default=ROOT / "models" / "yolov8n-pose.pt")
    parser.add_argument("--confianca", type=float, default=0.5)
    parser.add_argument("--confianca-bolsa", type=float, default=0.35)
    parser.add_argument("--observacoes", type=int, default=2, help="Análises com o punho na bolsa para disparar.")
    args = parser.parse_args(argv)

    os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    from detector.detector import Detector
    from detector.pose import PoseEstimator
    from events.hand_in_bag import BAG_LABELS, HandInBagDetector

    videos = list_videos(args.caminhos)
    if not videos:
        print("Nenhum vídeo encontrado.", file=sys.stderr)
        return 1
    detector = Detector(str(args.modelo), args.confianca, 640, ["person", *sorted(BAG_LABELS)])
    detector.configure_class_confidence({label: args.confianca_bolsa for label in BAG_LABELS})
    pose = PoseEstimator(str(args.pose), args.confianca, 640)

    def rule_factory():
        return HandInBagDetector(bag_confidence=args.confianca_bolsa, min_observations=args.observacoes,
                                 require_products_zone=False)

    print(f"Motores: detector {detector.backend}, pose {pose.backend} · pose {args.fps:g}/s, "
          f"objetos {args.objetos_fps:g}/s · {len(videos)} vídeo(s)\n")
    rows, all_times = [], []
    for video in videos:
        facts, times, seconds = analyse(video, detector, pose, rule_factory, args.fps, args.objetos_fps)
        all_times += times
        expected = expected_of(video)
        fired = bool(facts)
        when = f"em {facts[0]['occurred_at']:.1f} s" if facts else ""
        verdict = "" if expected is None else ("acerto" if fired == expected else "erro")
        label = {True: "furto", False: "normal", None: "?"}[expected]
        rows.append((expected, fired))
        print(f"{video.name:<28} {label:<7} {seconds:5.1f} s  "
              f"{'DISPAROU ' + when if fired else 'não disparou':<24} {verdict}")
    print()
    known = [(expected, fired) for expected, fired in rows if expected is not None]
    if known:
        thefts = [fired for expected, fired in known if expected]
        normals = [fired for expected, fired in known if not expected]
        if thefts:
            print(f"Furtos com disparo: {sum(thefts)} de {len(thefts)}")
        if normals:
            print(f"Normais com disparo (alarme falso): {sum(normals)} de {len(normals)}")
    if all_times:
        print(f"Tempo por análise (pose + objetos quando roda): mediana {1000 * statistics.median(all_times):.1f} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
