#!/usr/bin/env python3
"""
student_agent.py — агент ученика.
- Захватывает экран и шлёт JPEG-кадры директору (TCP).
- Принимает от директора команды:
    SHOW_PHOTO <size>\n<bytes>   — показать фото на весь экран
    STOP_PHOTO\n                 — убрать фото
"""

import io
import os
import socket
import struct
import sys
import threading
import time
import tkinter as tk

import mss
from PIL import Image

TARGET_IP = os.environ.get("DIRECTOR_IP", "26.124.146.217")
TARGET_PORT = int(os.environ.get("DIRECTOR_PORT", "5000"))
FPS = int(os.environ.get("STREAM_FPS", "30"))
QUALITY = 70
SCALE = 0.75


class PhotoWindow:
    """Полноэкранное окно с фото поверх всего."""

    def __init__(self):
        self.root = None
        self.label = None

    def show(self, pil_img: Image.Image):
        self.close()
        root = tk.Tk()
        root.title("")
        root.configure(bg="black")
        root.attributes("-fullscreen", True)
        root.attributes("-topmost", True)
        try:
            root.config(cursor="none")
        except Exception:
            pass
        root.bind("<Escape>", lambda _e: self.close())

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        iw, ih = pil_img.size
        scale = min(sw / iw, sh / ih)
        resized = pil_img.resize((int(iw * scale), int(ih * scale)), Image.BILINEAR)
        self._tk_img = __import__("PIL.ImageTk", fromlist=["ImageTk"]).PhotoImage(resized)

        label = tk.Label(root, image=self._tk_img, bg="black")
        label.pack(expand=True)
        self.root = root
        self.label = label
        root.mainloop()

    def close(self):
        if self.root is not None:
            try:
                self.root.destroy()
            except Exception:
                pass
        self.root = None
        self.label = None


photo_win = PhotoWindow()
photo_lock = threading.Lock()


def recv_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def stream_loop(target_ip, target_port, stop_event):
    while not stop_event.is_set():
        sock = None
        try:
            sock = socket.create_connection((target_ip, target_port), timeout=5.0)
            sock.settimeout(None)
            sct = mss.mss()
            monitor = sct.monitors[1]
            interval = 1.0 / FPS

            # Поток приёма команд от директора (показ фото)
            def cmd_reader():
                try:
                    while not stop_event.is_set():
                        data = sock.recv(4096)
                        if not data:
                            break
                        text = data.decode("utf-8", errors="ignore")
                        if "STOP_PHOTO" in text:
                            with photo_lock:
                                photo_win.close()
                        elif "SHOW_PHOTO" in text:
                            # ожидаем размер и данные
                            # формат: SHOW_PHOTO <size>\n
                            # проще: директор шлёт [4 байта длины][JPEG]
                            # но команда приходит как ASCII; обработаем:
                            pass
                except Exception:
                    pass

            threading.Thread(target=cmd_reader, daemon=True).start()

            while not stop_event.is_set():
                t0 = time.time()
                img = sct.grab(monitor)
                pil = Image.frombytes("RGB", img.size, img.rgb)
                pil = pil.resize(
                    (max(1, int(pil.width * SCALE)), max(1, int(pil.height * SCALE))),
                    Image.BILINEAR
                )
                buf = io.BytesIO()
                pil.save(buf, format="JPEG", quality=QUALITY)
                jpeg = buf.getvalue()
                sock.sendall(struct.pack("!I", len(jpeg)) + jpeg)

                sleep = interval - (time.time() - t0)
                if sleep > 0:
                    time.sleep(sleep)
        except (BrokenPipeError, ConnectionResetError, OSError):
            time.sleep(2.0)
        finally:
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass


def photo_command_loop(target_ip, target_port, stop_event):
    """Отдельное TCP-соединение для команд фото: SHOW_PHOTO / STOP_PHOTO."""
    while not stop_event.is_set():
        try:
            sock = socket.create_connection((target_ip, target_port), timeout=5.0)
            sock.settimeout(1.0)
            while not stop_event.is_set():
                try:
                    header = sock.recv(4)
                except socket.timeout:
                    continue
                if not header or len(header) < 4:
                    break
                size = int.from_bytes(header, "big")
                if size <= 0 or size > 20_000_000:
                    break
                payload = recv_exact(sock, size)
                if payload is None:
                    break
                try:
                    img = Image.open(io.BytesIO(payload)).convert("RGB")
                    with photo_lock:
                        threading.Thread(
                            target=photo_win.show, args=(img,), daemon=True
                        ).start()
                except Exception:
                    pass
            sock.close()
        except Exception:
            time.sleep(2.0)


def main():
    stop_event = threading.Event()
    threading.Thread(target=stream_loop, args=(TARGET_IP, TARGET_PORT, stop_event), daemon=True).start()
    threading.Thread(target=photo_command_loop, args=(TARGET_IP, TARGET_PORT + 1, stop_event), daemon=True).start()

    # скрываем консоль
    if sys.platform == "win32":
        try:
            import ctypes
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass

    while True:
        time.sleep(1)


if __name__ == "__main__":
    main()
