#!/usr/bin/env python3
"""
student_agent.py — скрытый агент ученика.
Запуск: pythonw student_agent.py --target <IP директора> --port 5000 --fps 60
"""
import argparse, io, os, socket, sys, time
import mss
from PIL import Image

def hide_console():
    if sys.platform == "win32":
        try:
            import ctypes
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass
    elif sys.platform in ("linux", "darwin"):
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            os.dup2(devnull, sys.stderr.fileno())
        except Exception:
            pass

def run(target, port, fps, quality, scale):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
    sct = mss.mss()
    monitor = sct.monitors[1]
    interval = 1.0 / fps
    frame_id = 0

    while True:
        t0 = time.time()
        img = sct.grab(monitor)
        pil = Image.frombytes("RGB", img.size, img.rgb)
        if scale != 1.0:
            pil = pil.resize((max(1, int(pil.width * scale)),
                              max(1, int(pil.height * scale))), Image.BILINEAR)
        buf = io.BytesIO()
        pil.save(buf, format="JPEG", quality=quality)
        jpeg = buf.getvalue()
        packet = frame_id.to_bytes(4, "big") + jpeg
        if len(packet) > 60000:
            buf = io.BytesIO()
            pil.save(buf, format="JPEG", quality=max(20, quality - 25))
            packet = frame_id.to_bytes(4, "big") + buf.getvalue()
        try:
            sock.sendto(packet, (target, port))
        except OSError:
            pass
        frame_id += 1
        sleep = interval - (time.time() - t0)
        if sleep > 0:
            time.sleep(sleep)

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--target", required=True, help="IP директора в Radmin VPN (например 26.XX.XX.XX)")
    p.add_argument("--port", type=int, default=5000)
    p.add_argument("--fps", type=int, default=30, choices=[30, 60])
    p.add_argument("--quality", type=int, default=70)
    p.add_argument("--scale", type=float, default=0.75)
    p.add_argument("--no-hide", action="store_true")
    a = p.parse_args()
    if not a.no_hide:
        hide_console()
    run(a.target, a.port, a.fps, a.quality, a.scale)
