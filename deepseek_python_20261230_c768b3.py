import ctypes
from ctypes import wintypes
import os
import socket
import struct
import sys
import threading
import time
import zlib

HOST = "0.0.0.0"
PORT = 50555
DISCOVERY_PORT = 50556
STUDENT_NAME = os.environ.get("STUDENT_NAME", socket.gethostname())
DISCOVERY_TARGET = "<broadcast>"

# Масштаб для экономии канала без JPEG-кодека (1 = полный экран, 2 = в 2 раза меньше по каждой стороне)
SCALE_DIV = 2


def hide_console():
    if sys.platform != "win32":
        return
    try:
        k32 = ctypes.windll.kernel32
        u32 = ctypes.windll.user32
        hwnd = k32.GetConsoleWindow()
        if hwnd:
            u32.ShowWindow(hwnd, 0)
        k32.FreeConsole()
    except Exception:
        pass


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


def capture_screen_zlib(scale_div: int = 2):
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    src_w = user32.GetSystemMetrics(0)
    src_h = user32.GetSystemMetrics(1)
    dst_w = max(1, src_w // scale_div)
    dst_h = max(1, src_h // scale_div)

    hdc_screen = user32.GetDC(None)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbm = gdi32.CreateCompatibleBitmap(hdc_screen, dst_w, dst_h)
    old_bm = gdi32.SelectObject(hdc_mem, hbm)

    gdi32.SetStretchBltMode(hdc_mem, 3)  # HALFTONE
    gdi32.StretchBlt(hdc_mem, 0, 0, dst_w, dst_h, hdc_screen, 0, 0, src_w, src_h, SRCCOPY)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = dst_w
    bmi.bmiHeader.biHeight = -dst_h  # top-down BGRx
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0

    buf_size = dst_w * dst_h * 4
    buf = ctypes.create_string_buffer(buf_size)
    gdi32.GetDIBits(hdc_mem, hbm, 0, dst_h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)

    gdi32.SelectObject(hdc_mem, old_bm)
    gdi32.DeleteObject(hbm)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(None, hdc_screen)

    # Конвертация BGRX -> RGB и сжатие
    raw = bytearray(buf.raw)
    rgb = bytearray(dst_w * dst_h * 3)
    rgb[0::3] = raw[2::4]
    rgb[1::3] = raw[1::4]
    rgb[2::3] = raw[0::4]

    compressed = zlib.compress(bytes(rgb), level=1)
    header = struct.pack("!BHH", 1, dst_w, dst_h)  # format=1 (zlib RGB), width, height
    return header + compressed


class StreamState:
    def __init__(self):
        self.fps = 30
        self.active = True
        self.lock = threading.Lock()


def discovery_beacon(state: StreamState):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    payload = f"RADMIN_STUDENT|{STUDENT_NAME}|{PORT}".encode("utf-8")
    while state.active:
        try:
            sock.sendto(payload, (DISCOVERY_TARGET, DISCOVERY_PORT))
        except OSError:
            pass
        time.sleep(2.0)
    sock.close()


def handle_client(conn: socket.socket, state: StreamState):
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        name_bytes = STUDENT_NAME.encode("utf-8")
        conn.sendall(struct.pack("!I", len(name_bytes)) + name_bytes)

        def recv_commands():
            try:
                while state.active:
                    data = conn.recv(64)
                    if not data:
                        break
                    for line in data.decode("utf-8", errors="ignore").splitlines():
                        if line.startswith("FPS:"):
                            val = int(line.split(":", 1)[1])
                            if val in (15, 30, 60):
                                with state.lock:
                                    state.fps = val
            except Exception:
                pass

        threading.Thread(target=recv_commands, daemon=True).start()

        while state.active:
            with state.lock:
                target_fps = state.fps
            t0 = time.perf_counter()
            payload = capture_screen_zlib(SCALE_DIV)
            conn.sendall(struct.pack("!I", len(payload)) + payload)
            delay = max(0.0, (1.0 / target_fps) - (time.perf_counter() - t0))
            if delay > 0:
                time.sleep(delay)
    except OSError:
        pass
    finally:
        conn.close()


def main():
    hide_console()
    state = StreamState()
    threading.Thread(target=discovery_beacon, args=(state,), daemon=True).start()

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((HOST, PORT))
    server.listen(8)

    try:
        while True:
            conn, _addr = server.accept()
            threading.Thread(target=handle_client, args=(conn, state), daemon=True).start()
    except KeyboardInterrupt:
        state.active = False
        server.close()


if __name__ == "__main__":
    main()
