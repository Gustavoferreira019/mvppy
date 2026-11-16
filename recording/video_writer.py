"""H.264 MP4 writer backed by the bundled FFmpeg executable."""

from pathlib import Path
import subprocess

import imageio_ffmpeg
import numpy as np


class H264Writer:
    def __init__(self, path, fps, size, crf=20):
        self.path = Path(path)
        self.width, self.height = map(int, size)
        self.closed = False
        self.error_path = self.path.with_suffix(self.path.suffix + ".encoder.log")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.error_file = self.error_path.open("wb")
        command = [
            imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
            "-nostdin", "-y", "-f", "rawvideo", "-pixel_format", "bgr24",
            "-video_size", f"{self.width}x{self.height}", "-framerate", str(float(fps)),
            "-i", "pipe:0", "-an", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", str(int(crf)), "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(self.path),
        ]
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE,
                                            stdout=subprocess.DEVNULL, stderr=self.error_file,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            self.error_file.close()
            self.error_path.unlink(missing_ok=True)
            raise

    def isOpened(self):
        return not self.closed and self.process.poll() is None

    def write(self, frame):
        if self.closed:
            raise RuntimeError("Codificador de vídeo já foi encerrado")
        if frame.shape[:2] != (self.height, self.width):
            raise ValueError("Dimensão do quadro mudou durante a gravação")
        if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError("Quadro BGR inválido")
        try:
            self.process.stdin.write(np.ascontiguousarray(frame).tobytes())
        except (BrokenPipeError, OSError) as failure:
            raise RuntimeError(self._error() or "FFmpeg parou durante a gravação") from failure

    def _error(self):
        self.error_file.flush()
        try:
            return self.error_path.read_text(encoding="utf-8", errors="replace")[-2000:].strip()
        except OSError:
            return ""

    def release(self):
        if self.closed:
            return
        self.closed = True
        success = False
        try:
            self.process.stdin.close()
            try:
                code = self.process.wait(timeout=30)
            except subprocess.TimeoutExpired as failure:
                self.process.kill()
                self.process.wait()
                raise RuntimeError("FFmpeg não concluiu o vídeo em 30 segundos") from failure
            if code:
                raise RuntimeError(self._error() or f"FFmpeg terminou com código {code}")
            success = True
        finally:
            self.error_file.close()
            if success:
                self.error_path.unlink(missing_ok=True)
