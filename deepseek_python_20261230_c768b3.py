#!/usr/bin/env python3
"""
student_agent.py — ученик.
TCP 5000 — видео (директор подключается)
TCP 5001 — фото ([4б len][4б w][4б h][BGR24]; len=0 — закрыть)
UDP 50556 — discovery
Фото: Tkinter-окно overrideredirect(True), на весь экран, поверх всех.
Рисование — WinAPI GDI в HWND окна. PIL НЕ нужен.
"""

import ctypes
from ctypes import wintypes
import os
import queue
import socket
import struct
import sys
import threading
import time
import tkinter as tk
import zlib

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
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.c_void_p]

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
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.GetStockObject.restype = wintypes.HGDIOBJ
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP

kernel32.GetConsoleWindow.restype = wintypes.HWND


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


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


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


def hide_console():
    try:
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


# ---------------- Tkinter-показ фото ----------------
photo_queue: "queue.Queue[tuple[int, int, bytes] | None]" = queue.Queue()


def tk_photo_loop():
    root = tk.Tk()
    root.withdraw()

    win = None
    hwnd_win = None
    hbitmap = None
    bmp_w = 0
    bmp_h = 0

    def destroy_win():
        nonlocal win, hwnd_win, hbitmap
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        if hbitmap:
            try:
                gdi32.DeleteObject(hbitmap)
            except Exception:
                pass
        win = None
        hwnd_win = None
        hbitmap = None

    def make_dib(bgr: bytes, w: int, h: int):
        hdc = user32.GetDC(None)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 24
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if hbm and bits:
            ctypes.memmove(bits, bgr, len(bgr))
        user32.ReleaseDC(None, hdc)
        return hbm

    def paint(hwnd):
        if not hbitmap or bmp_w <= 0 or bmp_h <= 0:
            return
        hdc = user32.GetDC(hwnd)
        rc = RECT()
        user32.GetClientRect(hwnd, ctypes.byref(rc))
        cw = max(1, rc.right - rc.left)
        ch = max(1, rc.bottom - rc.top)

        brush = gdi32.GetStockObject(4)
        user32.FillRect(hdc, ctypes.byref(rc), brush)

        hdc_mem = gdi32.CreateCompatibleDC(hdc)
        old = gdi32.SelectObject(hdc_mem, hbitmap)
        scale = min(cw / bmp_w, ch / bmp_h)
        nw = max(1, int(bmp_w * scale))
        nh = max(1, int(bmp_h * scale))
        x = (cw - nw) // 2
        y = (ch - nh) // 2
        gdi32.SetStretchBltMode(hdc, 3)
        gdi32.StretchBlt(hdc, x, y, nw, nh, hdc_mem, 0, 0, bmp_w, bmp_h, SRCCOPY)
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc)

    def show(bgr: bytes, w: int, h: int):
        nonlocal win, hwnd_win, hbitmap, bmp_w, bmp_h
        destroy_win()

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()

        win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg="black")
        win.geometry(f"{sw}x{sh}+0+0")
        win.bind("<Escape>", lambda _e: photo_queue.put(None))
        win.focus_force()

        # получаем HWND окна Tkinter
        win.update_idletasks()
        hwnd_win = int(win.winfo_id())

        bmp_w, bmp_h = w, h
        hbitmap = make_dib(bgr, w, h)

        # первичная отрисовка
        paint(hwnd_win)

    def process():
        try:
            while True:
                item = photo_queue.get_nowait()
                if item is None:
                    destroy_win()
                else:
                    w, h, bgr = item
                    show(bgr, w, h)
        except queue.Empty:
            pass
        except Exception:
            pass
        root.after(50, process)

    root.after(50, process)
    root.mainloop()


def photo_request_close():
    photo_queue.put(None)


def photo_request_show(w: int, h: int, bgr: bytes):
    photo_queue.put((w, h, bgr))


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
                photo_request_close()
                continue
            if size > 50_000_000:
                break
            payload = recv_exact(conn, size)
            if payload is None:
                break
            if len(payload) < 8:
                continue
            w = int.from_bytes(payload[:4], "big")
            h = int.from_bytes(payload[4:8], "big")
            bgr = payload[8:]
            if len(bgr) != w * h * 3:
                continue
            photo_request_show(w, h, bgr)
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
