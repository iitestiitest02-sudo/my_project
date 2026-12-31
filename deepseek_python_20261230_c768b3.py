#!/usr/bin/env python3
"""
student_agent.py — ученик.
- Консоль полностью закрывается (FreeConsole + перезапуск через pythonw).
- TCP 5000: трансляция экрана. При подключении сначала шлёт screen_w,screen_h (8 байт).
- TCP 5001: фото [4б len][PNG]. Директор шлёт PNG уже в разрешении экрана ученика.
- UDP 50556: discovery.
- Фото: Tkinter overrideredirect(True), geometry = размер экрана, Label fill=BOTH.
"""

import ctypes
from ctypes import wintypes
import os
import queue
import socket
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
import zlib

# --- самоперезапуск через pythonw без консоли ---
def relaunch_without_console():
    if sys.platform != "win32":
        return
    if sys.argv and "--no-console" in sys.argv:
        return
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    pyw = os.path.join(exe_dir, "pythonw.exe")
    target = pyw if os.path.exists(pyw) else sys.executable

    creationflags = (
        subprocess.DETACHED_PROCESS
        | subprocess.CREATE_NEW_PROCESS_GROUP
        | subprocess.CREATE_NO_WINDOW
    )
    subprocess.Popen(
        [target, os.path.abspath(__file__), "--no-console"],
        creationflags=creationflags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def free_console():
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.kernel32.FreeConsole()
    except Exception:
        pass


STUDENT_NAME = os.environ.get("STUDENT_NAME", socket.gethostname())
STREAM_PORT = 5000
PHOTO_PORT = 5001
DISCOVERY_PORT = 50556
DISCOVERY_TARGET = "<broadcast>"
FPS = 30
SCALE_DIV = 2

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0

user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
gdi32.StretchBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD
]
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]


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


def capture_screen_rgb(scale_div=2):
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


# ---------------- Tkinter показ PNG ----------------
photo_queue: "queue.Queue[bytes | None]" = queue.Queue()


def tk_photo_loop():
    root = tk.Tk()
    root.withdraw()

    win = None
    lbl = None
    tk_img = None

    def destroy_win():
        nonlocal win, lbl, tk_img
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        win = None
        lbl = None
        tk_img = None

    def show_png(png_bytes: bytes):
        nonlocal win, lbl, tk_img
        destroy_win()

        tmp = os.path.join(os.environ.get("TEMP", "."), "_student_fs.png")
        with open(tmp, "wb") as f:
            f.write(png_bytes)

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()

        win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg="black")
        win.geometry(f"{sw}x{sh}+0+0")
        win.lift()
        win.focus_force()

        try:
            tk_img = tk.PhotoImage(file=tmp)
        except Exception:
            tk_img = None

        if tk_img is not None:
            # Директор шлёт PNG уже в разрешении экрана ученика — показываем 1:1
            # Но если размеры не совпали — всё равно вписываем в левый верхний угол
            # и растягиваем контейнером Label с fill=BOTH, expand=True
            lbl = tk.Label(win, image=tk_img, bg="black", borderwidth=0, highlightthickness=0)
            lbl.image = tk_img
            lbl.pack(fill=tk.BOTH, expand=True)
        else:
            lbl = tk.Label(win, bg="black", borderwidth=0, highlightthickness=0)
            lbl.pack(fill=tk.BOTH, expand=True)

        win.bind("<Escape>", lambda _e: photo_queue.put(None))

    def process():
        try:
            while True:
                item = photo_queue.get_nowait()
                if item is None:
                    destroy_win()
                else:
                    show_png(item)
        except queue.Empty:
            pass
        except Exception:
            pass
        root.after(50, process)

    root.after(50, process)
    root.mainloop()


# ---------------- discovery ----------------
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


# ---------------- TCP серверы ----------------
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
    try:
        # Сначала сообщаем директору разрешение экрана
        sw = max(1, user32.GetSystemMetrics(0))
        sh = max(1, user32.GetSystemMetrics(1))
        conn.sendall(struct.pack("!II", sw, sh))
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        return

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
                photo_queue.put(None)
                continue
            if size > 50_000_000:
                break
            payload = recv_exact(conn, size)
            if payload is None:
                break
            photo_queue.put(payload)
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    # Первый запуск: перезапускаемся через pythonw без консоли и выходим
    if "--no-console" not in sys.argv:
        relaunch_without_console()
        os._exit(0)

    free_console()

    stop_event = threading.Event()
    threading.Thread(target=discovery_beacon, args=(stop_event,), daemon=True).start()
    threading.Thread(target=stream_server, daemon=True).start()
    threading.Thread(target=photo_server, daemon=True).start()
    tk_photo_loop()
