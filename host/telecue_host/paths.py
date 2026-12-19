"""Where the host keeps its files: %LOCALAPPDATA%\\Telecue on Windows, ~/.local/share/telecue elsewhere."""
import os
import sys


def data_dir():
    override = os.environ.get("TELECUE_DATA")
    if override:
        path = override
    elif sys.platform == "win32":
        path = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Telecue")
    else:
        path = os.path.join(os.path.expanduser("~"), ".local", "share", "telecue")
    os.makedirs(path, exist_ok=True)
    return path


def data_file(*parts):
    path = os.path.join(data_dir(), *parts)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path
