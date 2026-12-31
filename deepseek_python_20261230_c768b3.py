#!/usr/bin/env python3
"""
student_agent.py — ученик.
- TCP 5000: трансляция экрана.
- TCP 5001: приём фото ([4 байта длина][JPEG], 0 — закрыть).
- UDP 50556: discovery.
- Фото открывается БЕЗ рамок, на весь экран, поверх всего (WinAPI GDI, без PIL).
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

# ---------- WinAPI ----------
user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32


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

# ---------- захват экрана ----------
def capture_screen_rgb(scale_div: int = 2):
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
            hwnd = kernel32.GetConsoleWindow()
            if hwnd:
                user32.ShowWindow(hwnd, 0)
        except Exception:
            pass


# ---------- полноэкранное окно без рамок (WinAPI) ----------
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WM_PAINT = 0x000F
WM_DESTROY = 0x0002
WM_KEYDOWN = 0x0100
VK_ESCAPE = 0x1B
SW_SHOW = 5

class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]

class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

class BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", wintypes.LPVOID),
    ]


class FullscreenPhotoWindow:
    """Окно без рамок на весь экран с картинкой (GDI, без PIL)."""

    def __init__(self):
        self.hwnd = None
        self.hbitmap = None
        self.bmp_w = 0
        self.bmp_h = 0
        self.thread = None
        self.closing = False
        self._wndproc_ref = None

    def show(self, bmp_bytes: bytes, w: int, h: int):
        """
        bmp_bytes — 32-битный BGRA или 24-битный BGR (тут передаём 24-bit BGR top-down).
        Для простоты принимаем 24-битный BGR (w*h*3), преобразуем в DIB.
        """
        self.close()
        self.bmp_w, self.bmp_h = w, h
        self._bmp_bytes = bmp_bytes
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def close(self):
        if self.hwnd:
            try:
                user32.PostMessageW(self.hwnd, 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                pass
        self.hwnd = None

    def _run(self):
        hinst = kernel32.GetModuleHandleW(None)
        class_name = "StudentFullscreenPhotoWnd"
        self._wndproc_ref = WNDPROC(self._wndproc)

        wc = WNDCLASSW()
        wc.style = 0
        wc.lpfnWndProc = self._wndproc_ref
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = hinst
        wc.hIcon = None
        wc.hCursor = user32.LoadCursorW(None, 32512)  # IDC_ARROW
        wc.hbrBackground = gdi32.GetStockObject(4)  # BLACK_BRUSH
        wc.lpszMenuName = None
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)

        hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            class_name,
            "",
            WS_POPUP | WS_VISIBLE,
            0, 0, sw, sh,
            None, None, hinst, None
        )
        if not hwnd:
            return
        self.hwnd = hwnd

        # Создаём DIB из BGR24 (переворачиваем по вертикали)
        self.hbitmap = self._create_dib(self._bmp_bytes, self.bmp_w, self.bmp_h)
        user32.ShowWindow(hwnd, SW_SHOW)
        user32.UpdateWindow(hwnd)
        user32.SetForegroundWindow(hwnd)

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _create_dib(self, bgr: bytes, w: int, h: int):
        hdc = user32.GetDC(None)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 24
        bmi.bmiHeader.biCompression = 0
        bits_ptr = ctypes.c_void_p()
        hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if hbm and bits_ptr:
            ctypes.memmove(bits_ptr, bgr, len(bgr))
        user32.ReleaseDC(None, hdc)
        return hbm

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_PAINT:
            ps = wintypes.PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            rect = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            cw, ch = rect.right - rect.left, rect.bottom - rect.top

            # залить чёрным
            brush = gdi32.GetStockObject(4)
            user32.FillRect(hdc, ctypes.byref(rect), brush)

            if self.hbitmap:
                hdc_mem = gdi32.CreateCompatibleDC(hdc)
                old = gdi32.SelectObject(hdc_mem, self.hbitmap)
                scale = min(cw / self.bmp_w, ch / self.bmp_h)
                nw, nh = int(self.bmp_w * scale), int(self.bmp_h * scale)
                x = (cw - nw) // 2
                y = (ch - nh) // 2
                gdi32.SetStretchBltMode(hdc, 3)
                gdi32.StretchBlt(hdc, x, y, nw, nh, hdc_mem, 0, 0, self.bmp_w, self.bmp_h, SRCCOPY)
                gdi32.SelectObject(hdc_mem, old)
                gdi32.DeleteDC(hdc_mem)

            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == WM_KEYDOWN and wparam == VK_ESCAPE:
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            if self.hbitmap:
                try:
                    gdi32.DeleteObject(self.hbitmap)
                except Exception:
                    pass
                self.hbitmap = None
            self.hwnd = None
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


# ---------- очередь фото ----------
photo_queue: "queue.Queue[tuple[str, bytes, int, int] | None]" = queue.Queue()
photo_window = FullscreenPhotoWindow()


def _decode_jpeg_to_bgr(jpeg_bytes: bytes):
    """Декодируем JPEG без PIL: через WinAPI + WIC? Проще — через GDI+ (gdiplus) не всегда.
    Используем встроенный Windows Imaging Component через ctypes? Слишком громоздко.
    Поэтому используем простой трюк: PIL, если есть; иначе — минимальный JPEG-декодер невозможен.
    Но т.к. у ученика может не быть PIL, директор шлёт не JPEG, а BMP (24-bit BGR) — без сжатия.
    Тогда PIL не нужен вообще.
    """
    raise NotImplementedError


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
    """Формат: [4 байта длины][4 байта w][4 байта h][BGR24]  либо длина=0 — закрыть."""
    try:
        while True:
            hdr = recv_exact(conn, 4)
            if not hdr:
                break
            size = int.from_bytes(hdr, "big")
            if size == 0:
                photo_window.close()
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
            photo_window.show(bgr, w, h)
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
    while True:
        time.sleep(1)
