#!/usr/bin/env python3
"""
student_agent.py — ученик.
- Транслирует экран на директора по TCP (порт 5000).
- Принимает фото по TCP (порт 5001) и показывает его на весь экран.
- Не требует сторонних библиотек (только стандартная библиотека + ctypes на Windows).
"""

import ctypes
from ctypes import wintypes
import io
import os
import socket
import struct
import sys
import threading
import time
import zlib
import tkinter as tk

TARGET_IP = os.environ.get("DIRECTOR_IP", "26.124.146.217")
STREAM_PORT = 5000
PHOTO_PORT = 5001
FPS = 30
SCALE_DIV = 2

# ---------- WinAPI захват экрана (без mss/PIL) ----------
class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]

class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0


def capture_screen_rgb(scale_div: int = 2):
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    src_w = max(1, user32.GetSystemMetrics(0))
    src_h = max(1, user32.GetSystemMetrics(1))
    dst_w = max(1, src_w // scale_div)
    dst_h = max(1, src_h // scale_div)

    hdc_screen = user32.GetDC(None)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbm = gdi32.CreateCompatibleBitmap(hdc_screen, dst_w, dst_h)
    old_bm = gdi32.SelectObject(hdc_mem, hbm)

    gdi32.SetStretchBltMode(hdc_mem, 3)
    gdi32.StretchBlt(hdc_mem, 0, 0, dst_w, dst_h, hdc_screen, 0, 0, src_w, src_h, SRCCOPY)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = dst_w
    bmi.bmiHeader.biHeight = -dst_h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0

    buf = ctypes.create_string_buffer(dst_w * dst_h * 4)
    gdi32.GetDIBits(hdc_mem, hbm, 0, dst_h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)

    gdi32.SelectObject(hdc_mem, old_bm)
    gdi32.DeleteObject(hbm)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(None, hdc_screen)

    raw = bytearray(buf.raw)
    rgb = bytearray(dst_w * dst_h * 3)
    rgb[0::3] = raw[2::4]
    rgb[1::3] = raw[1::4]
    rgb[2::3] = raw[0::4]
    return dst_w, dst_h, bytes(rgb)


# ---------- трансляция экрана ----------
def stream_loop(stop_event):
    while not stop_event.is_set():
        sock = None
        try:
            sock = socket.create_connection((TARGET_IP, STREAM_PORT), timeout=5.0)
            sock.settimeout(None)
            interval = 1.0 / FPS
            while not stop_event.is_set():
                t0 = time.time()
                w, h, rgb = capture_screen_rgb(SCALE_DIV)
                comp = zlib.compress(rgb, level=1)
                payload = struct.pack("!BHH", 1, w, h) + comp
                sock.sendall(struct.pack("!I", len(payload)) + payload)
                sleep = interval - (time.time() - t0)
                if sleep > 0:
                    time.sleep(sleep)
        except Exception:
            time.sleep(2.0)
        finally:
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass


# ---------- показ фото на весь экран ----------
photo_root = None
photo_lock = threading.Lock()


def show_photo_bytes(jpeg_bytes: bytes):
    global photo_root
    with photo_lock:
        if photo_root is not None:
            try:
                photo_root.destroy()
            except Exception:
                pass
            photo_root = None
        if not jpeg_bytes:
            return
        try:
            from PIL import Image, ImageTk
            img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
            sw = tk.Tk().winfo_screenwidth()  # временно, чтобы получить размер экрана
        except Exception:
            # PIL нет — сохраним в файл и откроем средствами Windows
            tmp = os.path.join(os.environ.get("TEMP", "."), "_photo_fullscreen.jpg")
            with open(tmp, "wb") as f:
                f.write(jpeg_bytes)
            os.startfile(tmp)
            return

        root = tk.Tk()
        root.configure(bg="black")
        root.attributes("-fullscreen", True)
        root.attributes("-topmost", True)
        try:
            root.config(cursor="none")
        except Exception:
            pass
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        iw, ih = img.size
        scale = min(sw / iw, sh / ih)
        resized = img.resize((int(iw * scale), int(ih * scale)), Image.BILINEAR)
        tk_img = ImageTk.PhotoImage(resized)
        lbl = tk.Label(root, image=tk_img, bg="black")
        lbl.image = tk_img
        lbl.pack(expand=True)
        root.bind("<Escape>", lambda _e: root.destroy())
        photo_root = root
        root.mainloop()


def photo_loop(stop_event):
    while not stop_event.is_set():
        sock = None
        try:
            sock = socket.create_connection((TARGET_IP, PHOTO_PORT), timeout=5.0)
            sock.settimeout(1.0)
            while not stop_event.is_set():
                try:
                    hdr = sock.recv(4)
                except socket.timeout:
                    continue
                if not hdr or len(hdr) < 4:
                    break
                size = int.from_bytes(hdr, "big")
                if size == 0:
                    show_photo_bytes(b"")  # закрыть фото
                    continue
                buf = bytearray()
                while len(buf) < size:
                    chunk = sock.recv(size - len(buf))
                    if not chunk:
                        break
                    buf.extend(chunk)
                if len(buf) == size:
                    threading.Thread(target=show_photo_bytes, args=(bytes(buf),), daemon=True).start()
        except Exception:
            time.sleep(2.0)
        finally:
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass


def hide_console():
    if sys.platform == "win32":
        try:
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass


if __name__ == "__main__":
    hide_console()
    stop_event = threading.Event()
    threading.Thread(target=stream_loop, args=(stop_event,), daemon=True).start()
    threading.Thread(target=photo_loop, args=(stop_event,), daemon=True).start()
    while True:
        time.sleep(1)
