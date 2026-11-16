"""Compare 30-second MP4 compression without changing the product pipeline.

The baseline repeats existing encoded frames if the input is shorter than the
requested duration. The lossless candidate checks whether a large reduction
is possible without changing decoded pixels; CRF candidates quantify the
quality/size tradeoff. All artifacts stay under the chosen local output path.
"""

import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import re
import shutil
import subprocess

import cv2


ROOT = Path(__file__).resolve().parents[1]
ENCODINGS = [
    ("h264_lossless", "libx264", 0),
    ("h264_crf18", "libx264", 18),
    ("h264_crf20", "libx264", 20),
    ("h264_crf22", "libx264", 22),
    ("h264_crf24", "libx264", 24),
    ("h264_crf26", "libx264", 26),
    ("hevc_crf20", "libx265", 20),
    ("hevc_crf22", "libx265", 22),
    ("hevc_crf24", "libx265", 24),
]


def find_ffmpeg(explicit=None):
    if explicit:
        binary = Path(explicit).resolve()
        if not binary.is_file():
            raise FileNotFoundError(f"FFmpeg nao encontrado: {binary}")
        return str(binary)
    found = shutil.which("ffmpeg")
    if found:
        return found
    cached = ROOT / "state" / "ffmpeg.exe"
    if cached.is_file():
        return str(cached)
    raise FileNotFoundError("Instale FFmpeg ou informe --ffmpeg CAMINHO")


def run_ffmpeg(binary, arguments):
    command = [binary, "-hide_banner", "-nostdin", "-y", *map(str, arguments)]
    result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise RuntimeError(f"FFmpeg falhou ({result.returncode}):\n{result.stderr[-4000:]}")
    return result.stderr


def video_info(path):
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise RuntimeError(f"Nao foi possivel abrir o video: {path}")
        fps = capture.get(cv2.CAP_PROP_FPS)
        frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        if fps <= 0 or frames <= 0:
            raise RuntimeError(f"Video sem cadencia ou quadros validos: {path}")
        return {
            "bytes": path.stat().st_size,
            "width": int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
            "height": int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            "fps": round(fps, 3),
            "frames": frames,
            "seconds": round(frames / fps, 3),
        }
    finally:
        capture.release()


def compare_frames(binary, baseline, candidate):
    stderr = run_ffmpeg(binary, [
        "-i", baseline, "-i", candidate,
        "-filter_complex", "[0:v][1:v]ssim", "-an", "-f", "null", "NUL",
    ])
    score = re.search(r"All:([0-9.]+)", stderr)
    if not score:
        raise RuntimeError("FFmpeg nao retornou SSIM")
    stderr = run_ffmpeg(binary, [
        "-i", baseline, "-i", candidate,
        "-filter_complex", "[0:v][1:v]psnr", "-an", "-f", "null", "NUL",
    ])
    psnr = re.search(r"average:([0-9.]+|inf)", stderr)
    if not psnr:
        raise RuntimeError("FFmpeg nao retornou PSNR")
    value = float(psnr.group(1))
    return round(float(score.group(1)), 6), None if math.isinf(value) else round(value, 2)


def benchmark(input_path, output_dir, binary, seconds):
    output_dir.mkdir(parents=True, exist_ok=False)
    baseline = output_dir / "baseline.mp4"
    run_ffmpeg(binary, ["-stream_loop", "-1", "-i", input_path,
                        "-t", seconds, "-map", "0:v:0", "-an", "-c:v", "copy", baseline])
    reference = video_info(baseline)
    rows = []
    for name, codec, crf in ENCODINGS:
        video = output_dir / f"{name}.mp4"
        run_ffmpeg(binary, [
            "-i", baseline, "-map", "0:v:0", "-an", "-c:v", codec,
            "-preset", "medium", "-crf", crf, "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", video,
        ])
        info = video_info(video)
        if (info["width"], info["height"], info["fps"], info["frames"]) != (
            reference["width"], reference["height"], reference["fps"], reference["frames"]
        ):
            raise RuntimeError(f"A variante {name} alterou dimensoes, FPS ou quadros")
        ssim, psnr = compare_frames(binary, baseline, video)
        rows.append({"name": name, "codec": codec, "crf": crf, "file": str(video), **info,
                     "reduction_percent": round(100 * (1 - info["bytes"] / reference["bytes"]), 1),
                     "ssim": ssim, "psnr_db": psnr})
    report = {"input": str(input_path), "baseline": {"file": str(baseline), **reference},
              "variants": rows,
              "note": "SSIM/PSNR comparam pixels decodificados; revisao visual de rostos, maos e itens ainda e necessaria."}
    (output_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = ["# Benchmark de compressão", "", f"Fonte: `{input_path}`",
             f"Referência: {reference['bytes'] / 1024**2:.2f} MiB, {reference['seconds']:.2f} s, "
             f"{reference['width']}×{reference['height']}, {reference['fps']} fps", "",
             "| Versão | Tamanho (MiB) | Redução | SSIM | PSNR (dB) |", "|---|---:|---:|---:|---:|"]
    for row in rows:
        lines.append(f"| {row['name']} | {row['bytes'] / 1024**2:.2f} | "
                     f"{row['reduction_percent']:.1f}% | {row['ssim']:.6f} | "
                     f"{row['psnr_db'] if row['psnr_db'] is not None else '∞'} |")
    lines.extend(["", report["note"], ""])
    (output_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Video MP4 local a comparar")
    parser.add_argument("--output", type=Path, help="Diretorio novo para videos e relatorios")
    parser.add_argument("--ffmpeg", type=Path, help="Executavel FFmpeg; por padrao usa PATH ou state/ffmpeg.exe")
    parser.add_argument("--seconds", type=float, default=30, help="Duracao do teste (padrao: 30)")
    args = parser.parse_args()
    if not args.input.is_file():
        parser.error("--input deve apontar para um video existente")
    if not 1 <= args.seconds <= 120:
        parser.error("--seconds deve estar entre 1 e 120")
    output = args.output or ROOT / "state" / "compression-benchmark" / datetime.now().strftime("%Y%m%d-%H%M%S")
    report = benchmark(args.input.resolve(), output.resolve(), find_ffmpeg(args.ffmpeg), args.seconds)
    print((output / "report.md").resolve())
    for row in report["variants"]:
        print(f"{row['name']}: {row['bytes'] / 1024**2:.2f} MiB, "
              f"reducao {row['reduction_percent']:.1f}%, SSIM {row['ssim']:.6f}")


if __name__ == "__main__":
    main()
