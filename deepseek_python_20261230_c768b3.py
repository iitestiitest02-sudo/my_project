#!/usr/bin/env python3
"""
student_agent.py — ученик.
- TCP 5000: отдаёт кадры экрана директору.
- TCP 5001: принимает фото ([4 байта длина][JPEG] или 0 — закрыть).
- UDP 50556: discovery-маячок.
- Фото показывается во весь экран, без рамок, поверх панели задач.
"""

import ctypes
from ctypes import wintypes
import io
import os
import queue
import socket
import struct
import sys
import threading
import time
import zlib
import tkinter as tk

STUDENT_NAME = os.environ.get("STUDENT_NAME", socket.gethostname())
STREAM_PORT = 5000
PHOTO_PORT = 5001
DISCOVERY_PORT = 50556
DISCOVERY_TARGET = "<broadcast>"
FPS = 30
SCALE_DIV = 2


# ---------- WinAPI захват экрана ----------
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


def hide_console():
    if sys.platform == "win32":
        try:
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass


# ---------- потокобезопасный показ фото ----------
photo_queue: "queue.Queue[bytes | None]" = queue.Queue()


def tk_photo_loop():
    """Основной поток Tkinter: обрабатывает очередь показа/закрытия фото."""
    root = tk.Tk()
    root.withdraw()

    win = None
    lbl = None
    tk_img = None

    def process():
        nonlocal win, lbl, tk_img
        try:
            while True:
                item = photo_queue.get_nowait()
                if item is None:
                    # закрыть окно
                    if win is not None:
                        try:
                            win.destroy()
                        except Exception:
                            pass
                        win = None
                        lbl = None
                        tk_img = None
                    continue

                jpeg_bytes = item
                # закрыть предыдущее
                if win is not None:
                    try:
                        win.destroy()
                    except Exception:
                        pass
                    win = None
                    lbl = None
                    tk_img = None

                try:
                    from PIL import Image, ImageTk
                    img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
                except Exception:
                    # fallback: показать через временный файл
                    tmp = os.path.join(os.environ.get("TEMP", "."), "_student_photo.jpg")
                    with open(tmp, "wb") as f:
                        f.write(jpeg_bytes)
                    try:
                        os.startfile(tmp)
                    except Exception:
                        pass
                    continue

                # Размеры экрана (включая панель задач)
                sw = root.winfo_screenwidth()
                sh = root.winfo_screenheight()

                iw, ih = img.size
                scale = min(sw / iw, sh / ih)
                resized = img.resize((max(1, int(iw * scale)), max(1, int(ih * scale))), Image.BILINEAR)
                tk_img = ImageTk.PhotoImage(resized)

                win = tk.Toplevel(root)
                win.overrideredirect(True)       # без рамок и заголовка
                win.attributes("-topmost", True)  # поверх всех
                win.configure(bg="black")
                win.geometry(f"{sw}x{sh}+0+0")
                try:
                    win.config(cursor="none")
                except Exception:
                    pass

                lbl = tk.Label(win, image=tk_img, bg="black")
                lbl.image = tk_img
                lbl.pack(expand=True)

                # ESC тоже закрывает (на случай, если стоп-кнопка недоступна)
                win.bind("<Escape>", lambda _e: photo_queue.put(None))
                win.focus_force()
        except queue.Empty:
            pass
        except Exception:
            pass

        root.after(50, process)

    root.after(50, process)
    root.mainloop()


def request_close_photo():
    photo_queue.put(None)


def request_show_photo(jpeg_bytes: bytes):
    photo_queue.put(jpeg_bytes)


# ---------- discovery ----------
def discovery_beacon(stop_event):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    payload = f"RADMIN_STUDENT|{STUDENT_NAME}|{STREAM_PORT}".encode("utf-8")
    while not stop_event.is_set():
        try:
            sock.sendto(payload, (DISCOVERY_TARGET, DISCOVERY_PORT))
        except OSError:
            pass
        time.sleep(2.0)
    sock.close()


# ---------- TCP-серверы ----------
def stream_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", STREAM_PORT))
    srv.listen(4)
    while True:
        try:
            conn, _ = srv.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=_stream_client, args=(conn,), daemon=True).start()
        except Exception:
            time.sleep(0.5)


def _stream_client(conn):
    interval = 1.0 / FPS
    try:
        while True:
            t0 = time.time()
            w, h, rgb = capture_screen_rgb(SCALE_DIV)
            comp = zlib.compress(rgb, level=1)
            payload = struct.pack("!BHH", 1, w, h) + comp
            conn.sendall(struct.pack("!I", len(payload)) + payload)
            sleep = interval - (time.time() - t0)
            if sleep > 0:
                time.sleep(sleep)
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def recv_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def photo_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", PHOTO_PORT))
    srv.listen(4)
    while True:
        try:
            conn, _ = srv.accept()
            threading.Thread(target=_photo_client, args=(conn,), daemon=True).start()
        except Exception:
            time.sleep(0.5)


def _photo_client(conn):
    try:
        while True:
            hdr = recv_exact(conn, 4)
            if not hdr:
                break
            size = int.from_bytes(hdr, "big")
            if size == 0:
                request_close_photo()
                continue
            if size > 20_000_000:
                break
            payload = recv_exact(conn, size)
            if payload is None:
                break
            request_show_photo(payload)
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    hide_console()
    stop_event = threading.Event()
    threading.Thread(target=discovery_beacon, args=(stop_event,), daemon=True).start()
    threading.Thread(target=stream_server, daemon=True).start()
    threading.Thread(target=photo_server, daemon=True).start()
    tk_photo_loop()
