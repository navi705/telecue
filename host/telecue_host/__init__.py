"""Telecue native messaging host."""
import os

# yt-dlp loads plugins from folders other local accounts can write to (C:\etc\yt-dlp on Windows,
# sys.path, %APPDATA%). The host never uses plugins, so it loads none. Set before yt_dlp is imported.
os.environ["YTDLP_NO_PLUGINS"] = "1"

__version__ = "0.1.0"
