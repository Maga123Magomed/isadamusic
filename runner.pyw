"""
Держит бота запущенным 24/7 (без окна консоли):
- при каждом старте обновляет yt-dlp (YouTube часто ломает старые версии);
- если бот упал — перезапускает через 5 секунд;
- раз в сутки перезапускает бота, чтобы подтянуть свежий yt-dlp.
"""
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
PY = Path(sys.executable).with_name("python.exe")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RESTART_EVERY = 24 * 3600

while True:
    subprocess.run([str(PY), "-m", "pip", "install", "-q", "-U", "yt-dlp[default]"],
                   creationflags=NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proc = subprocess.Popen([str(PY), str(BASE / "bot.py")], cwd=BASE, creationflags=NO_WINDOW,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        proc.wait(timeout=RESTART_EVERY)
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait()
    time.sleep(5)
