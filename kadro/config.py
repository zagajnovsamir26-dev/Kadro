"""Константы, пути и цвета.

Приложение переносимое: ffmpeg ищем рядом с exe, настройки кладём в %APPDATA%.
"""

import os
import sys
from pathlib import Path

# Куда писать по умолчанию и где живут настройки
DEFAULT_OUT_DIR = Path.home() / "Videos" / "Kadro"
CONFIG_PATH = Path(os.environ.get("APPDATA") or Path.home()) / "Kadro" / "config.json"
LOG_PATH = Path(os.environ.get("TEMP") or Path.home()) / "kadro.log"

# Качество через CQP (постоянный квант). 22/24/26 — почти не отличить от 18 на глаз,
# а файл меньше на четверть.
PRESETS = {
    "Отличное": (22, 24, 26),
    "Хорошее": (26, 28, 30),
    "Лёгкое": (30, 32, 34),
}

FPS_CHOICES = (30, 60, 90, 120, 144, 165, 180)

SCALES = {
    "100%": 1.0,
    "75%": 0.75,
    "50%": 0.5,
    "1920×1080": (1920, 1080),
    "1280×720": (1280, 720),
}

CODECS = {
    "H.264 · AMD": "h264_amf",
    "HEVC · AMD": "hevc_amf",
    "H.264 · CPU": "libx264",
}

NO_AUDIO = "Без звука"

# Живое превью. 25 fps — глаз уже не видит покадровость, а GPU почти не занят.
# Пока идёт запись, превью и не нужно.
PREVIEW_FPS = 25

AUTOSTOP_CHOICES = ["Без ограничения", "1 минута", "3 минуты", "5 минут", "15 минут", "30 минут", "60 минут"]
COUNTDOWN_CHOICES = ["0", "3", "5"]

# Тёмная тема: как OBS/Discord — тёмный фон, серые карточки, один яркий акцент.
# Раньше была светлая «под Apple» с синим — выглядела как шаблон, выбросил.
BG = "#1b1c21"
CARD = "#232429"
FIELD = "#2b2c33"
BORDER = "#35363e"
HAIR = "#2e2f36"
TEXT = "#e9e9ec"
MUTED = "#9a9aa4"
ACCENT = "#ff7a18"
ACCENT_HOVER = "#ff8d3d"
REC = "#ff453a"
REC_HOVER = "#ff5d52"
SEG_BG = "#2f3038"
ACTIVE_SEG = "#3a3b45"
OK = "#30d158"

# UI_FONT = "Segoe UI"
# Segoe UI в тёмной теме читается мелко, системная - "Segoe UI Variable" уже,
# но пусть остаётся Segoe UI: а на Windows у неё есть нативное сглаживание.
UI_FONT = "Segoe UI"

# CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS:
# ffmpeg не должен мешать игре ни консолью, ни приоритетом.
CREATE_FLAGS = 0x08000000 | 0x00004000


def app_dir() -> Path:
    """Где лежит программа: рядом с exe в собранной версии, иначе — рядом со скриптом."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent