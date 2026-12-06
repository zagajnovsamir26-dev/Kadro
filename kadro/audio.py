"""Звук: системный, микрофон, dshow.

Пишем в отдельный .m4a параллельно с видео (подробности в core.py).
Если нужны обе дорожки — запускаем два рекордера и микшируем при склейке.
"""

import re
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from .config import CREATE_FLAGS, NO_AUDIO
from .core import FFMPEG


def dshow_audio_devices() -> list[str]:
    """Устройства, которые видит DirectShow (обычно микрофоны)."""
    try:
        out = subprocess.run(
            [FFMPEG, "-hide_banner", "-f", "dshow", "-list_devices", "true", "-i", "dummy"],
            capture_output=True, text=True, errors="replace", timeout=20,
            creationflags=CREATE_FLAGS,
        ).stderr
        return re.findall(r'"(.*?)"', out)
    except Exception:
        return []


def list_audio_sources():
    """Возвращает [(название, spec)] — всё, что можно выбрать в интерфейсе.

    spec = None для «Без звука», ("mic"|"loop", id) для soundcard,
    ("dshow", имя) для DirectShow.
    """
    items = [(NO_AUDIO, None)]

    try:
        import soundcard as sc

        for mic in sc.all_microphones(include_loopback=False):
            items.append((f"Микрофон: {mic.name}", ("mic", mic.id)))
        try:
            spk = sc.default_speaker()
            items.append((f"Звук системы: {spk.name}", ("loop", spk.id)))
        except Exception:
            pass
    except Exception:
        pass

    # Если soundcard недоступен, остаёмся на DirectShow
    if len(items) == 1:
        for dev in dshow_audio_devices():
            items.append((f"Микрофон: {dev}", ("dshow", dev)))
    return items


class AudioRecorder:
    """Пишет аудио из одного источника в .m4a отдельным процессом."""

    def __init__(self, spec, out_path: Path, rate: int = 48000):
        # spec: ("mic"|"loop", id) — через soundcard, или ("dshow", имя) — через DirectShow
        self.kind, self.dev_id = spec
        self.out_path = Path(out_path)
        self.rate = rate
        self.channels = 2 if self.kind == "loop" else 1
        self.proc = None
        self.thread = None
        self.started = 0.0
        self._stop_evt = threading.Event()

    def start(self):
        self.started = time.monotonic()

        if self.kind == "dshow":
            # DirectShow иногда буферизует помногу, поэтому задаём маленький буфер явно
            cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                   "-thread_queue_size", "1024", "-audio_buffer_size", "100",
                   "-f", "dshow", "-i", f"audio={self.dev_id}",
                   "-c:a", "aac", "-b:a", "192k", str(self.out_path)]
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         creationflags=CREATE_FLAGS)
            return

        # WASAPI-захват через soundcard: берём float-семплы и шлём в ffmpeg как s16le
        import soundcard as sc

        cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
               "-f", "s16le", "-ar", str(self.rate), "-ac", str(self.channels),
               "-i", "pipe:0", "-c:a", "aac", "-b:a", "192k", str(self.out_path)]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=CREATE_FLAGS)
        self.thread = threading.Thread(target=self._capture_loop, daemon=True)
        self.thread.start()

    def _capture_loop(self):
        import soundcard as sc

        try:
            mic = sc.get_microphone(id=self.dev_id, include_loopback=(self.kind == "loop"))
            with mic.recorder(samplerate=self.rate, channels=self.channels,
                              blocksize=2048) as rec:
                while not self._stop_evt.is_set():
                    data = rec.record(numframes=2048)
                    if self._stop_evt.is_set():
                        break
                    pcm = (np.clip(data, -1.0, 1.0) * 32767).astype("<i2").tobytes()
                    self.proc.stdin.write(pcm)
        except Exception:
            pass
        finally:
            try:
                self.proc.stdin.close()
            except Exception:
                pass

    def stop(self) -> Path | None:
        """Останавливает запись и возвращает путь к файлу, или None, если он пустой."""
        self._stop_evt.set()
        if self.thread:
            self.thread.join(timeout=6)
        if self.proc:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=20)
            except Exception:
                self.proc.kill()
        ok = self.out_path.exists() and self.out_path.stat().st_size > 0
        return self.out_path if ok else None