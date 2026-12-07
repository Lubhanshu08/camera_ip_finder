"""Double-click launcher for the local Camera Finder application."""
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import webbrowser

URL = 'http://127.0.0.1:8765'
ROOT = Path(__file__).resolve().parent


def is_ready():
    try:
        with urllib.request.urlopen(URL + '/api/status', timeout=1) as response:
            return isinstance(json.load(response).get('ffmpeg'), bool)
    except (OSError, ValueError, AttributeError):
        return False


def main():
    process = None
    if not is_ready():
        process = subprocess.Popen(
            [sys.executable, str(ROOT / 'server.py')], cwd=str(ROOT),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if is_ready():
                break
            if process.poll() is not None:
                raise RuntimeError('Camera Finder could not start. Another application may be using port 8765.')
            time.sleep(0.25)
        else:
            process.terminate()
            raise RuntimeError('Camera Finder did not become ready. Please try opening it again.')
    webbrowser.open(URL)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        import tkinter
        from tkinter import messagebox
        window = tkinter.Tk()
        window.withdraw()
        messagebox.showerror('Camera Finder', str(error))
        window.destroy()
