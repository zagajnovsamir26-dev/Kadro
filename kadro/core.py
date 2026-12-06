"""ffmpeg: поиск, команды захвата, склейка.

Видео и звук пишем двумя отдельными ffmpeg-процессами. Не ради красоты:
USB-микрофон умеет буферизовать так, что картинка проседает до 3 fps.
Два процесса друг другу не мешают, а в конце файлы просто склеиваются.
"""

import ctypes
import os
import re
import shutil
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

from .config import CREATE_FLAGS, app_dir


def find_ffmpeg():
    """Ищем ffmpeg рядом с exe, затем в PATH, затем в обычных местах установки."""
    for cand in (
        app_dir() / "ffmpeg.exe",
        app_dir() / "bin" / "ffmpeg.exe",
        Path(getattr(sys, "_MEIPASS", app_dir())) / "ffmpeg.exe",
    ):
        if cand.exists():
            return str(cand)

    found = shutil.which("ffmpeg")
    if found:
        return found

    for base in (
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/WinGet/Packages",
        Path("C:/ffmpeg/bin"),
    ):
        if base.exists():
            for hit in base.glob("*/**/bin/ffmpeg.exe"):
                return str(hit)
    return "ffmpeg"


FFMPEG = find_ffmpeg()


def _sibling(name: str) -> str:
    """ffprobe/ffplay лежат рядом с ffmpeg — найти их так же."""
    cand = Path(FFMPEG).with_name(name + Path(FFMPEG).suffix)
    return str(cand) if cand.exists() else name


FFPROBE = _sibling("ffprobe")
FFPLAY = _sibling("ffplay")

HAVE_FFPLAY = Path(FFPLAY).exists() if Path(FFPLAY).suffix else bool(shutil.which(FFPLAY))


def media_info(path) -> tuple[int, int, float]:
    """Возвращает (ширина, высота, длительность). Если ffprobe нет — парсит вывод ffmpeg."""
    path = str(path)
    try:
        out = subprocess.run(
            [FFPROBE, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:format=duration",
             "-of", "default=noprint_wrappers=1", path],
            capture_output=True, text=True, timeout=25, creationflags=CREATE_FLAGS,
        ).stdout
        vals = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        width = int(vals.get("width", 0) or 0)
        height = int(vals.get("height", 0) or 0)
        if width and height:
            return width, height, float(vals.get("duration", 0) or 0)
    except Exception:
        pass

    try:
        err = subprocess.run(
            [FFMPEG, "-hide_banner", "-i", path],
            capture_output=True, text=True, errors="replace",
            timeout=25, creationflags=CREATE_FLAGS,
        ).stderr
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
        v = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", err)
        return (int(v.group(1)) if v else 0), (int(v.group(2)) if v else 0), duration
    except Exception:
        return 0, 0, 0.0


def fmt_time(seconds: float) -> str:
    """12:34 или 1:02:03 — как в обычных плеерах."""
    seconds = max(0, int(seconds))
    h, m, s = seconds // 3600, (seconds % 3600) // 60, seconds % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def get_monitors() -> list[tuple[int, int, int, int]]:
    """Список мониторов в виде (left, top, width, height)."""

    rects: list[tuple[int, int, int, int]] = []

    def callback(hmon, hdc, lprc, lparam):
        r = lprc.contents
        rects.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    proto = ctypes.WINFUNCTYPE(
        ctypes.c_bool, wintypes.HMONITOR, wintypes.HDC,
        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM,
    )
    try:
        ctypes.windll.user32.EnumDisplayMonitors(None, None, proto(callback), 0)
    except Exception:
        pass
    return rects or [(0, 0, 0, 0)]


def video_args(codec, qp, fps=60):
    """Параметры кодировщика.

    CQP вместо битрейта: он сам подстраивается под картинку. На RX 5700
    пресет quality у AMF по качеству почти не лучше speed, а грузит больше —
    поэтому speed.
    """
    qi, qp_p, qb = qp
    if codec == "libx264":
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(qi), "-pix_fmt", "yuv420p"]
    return [
        "-c:v", codec, "-quality", "speed", "-rc", "cqp",
        "-qp_i", str(qi), "-qp_p", str(qp_p), "-qp_b", str(qb), "-pix_fmt", "yuv420p",
    ]


def build_capture_cmd(monitor_idx: int, size: tuple[int, int], out_path, fps: int = 60,
                      scale=1.0, qp=(22, 24, 26), codec: str = "h264_amf",
                      cursor: bool = True) -> list[str]:
    """Полная команда захвата экрана.

    ddagrab отдаёт кадры прямо с видеокарты (Desktop Duplication API),
    поэтому система почти не грузится — в отличие от старого GDI-захвата.
    """
    w, h = size
    tw, th = (scale if isinstance(scale, tuple) else (int(w * scale), int(h * scale)))
    tw, th = max(2, tw // 2 * 2), max(2, th // 2 * 2)

    mouse = 1 if cursor else 0
    chain = (f"ddagrab=output_idx={monitor_idx}:framerate={fps}:draw_mouse={mouse},"
             f"hwdownload,format=bgra")
    if (tw, th) != (w, h):
        chain += f",scale={tw}:{th}:flags=lanczos"
    chain += f",fps={fps}"

    cmd = [FFMPEG, "-hide_banner", "-loglevel", "warning", "-y",
           "-f", "lavfi", "-i", chain]
    cmd += video_args(codec, qp, fps)
    cmd += [str(out_path)]
    return cmd


def mux_av(video, audios, out, offset: float = 0.0) -> bool:
    """Склеивает видео и одну-две звуковые дорожки.

    Видео копируется без перекодирования — это быстро и не теряет качество.
    Если дорожек две (микрофон + система), их смешиваем amix'ом,
    при этом аудио перекодируется в AAC — на декодирование x264 не тратится ничего.
    """
    if not isinstance(audios, (list, tuple)):
        audios = [audios]

    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video)]
    for a in audios:
        # Звук стартует чуть позже видео — сдвигаем, чтобы всё сходилось
        if offset > 0.02:
            cmd += ["-itsoffset", f"{offset:.3f}"]
        cmd += ["-i", str(a)]

    if len(audios) <= 1:
        cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c", "copy", str(out)]
    else:
        filt = "".join(f"[{i + 1}:a]" for i in range(len(audios)))
        filt += f"amix=inputs={len(audios)}:duration=longest:dropout_transition=0[a]"
        cmd += ["-filter_complex", filt, "-map", "0:v:0", "-map", "[a]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(out)]

    try:
        r = subprocess.run(cmd, capture_output=True, timeout=3600, creationflags=CREATE_FLAGS)
        return r.returncode == 0 and Path(out).exists() and Path(out).stat().st_size > 0
    except Exception:
        return False


def audio_level(path) -> float | None:
    """Средняя громкость дорожки в дБ. Возвращает None, если звука нет или он не читается."""
    try:
        r = subprocess.run(
            [FFMPEG, "-hide_banner", "-i", str(path), "-vn",
             "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=180, creationflags=CREATE_FLAGS,
        )
        hit = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
        return float(hit.group(1)) if hit else None
    except Exception:
        return None