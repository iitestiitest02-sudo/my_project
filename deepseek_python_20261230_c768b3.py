#!/usr/bin/env python3
"""
director_app.py — панель директора.
- Подключается к ученику на 5000 для просмотра экрана.
- Подключается к ученику на 5001 и отправляет фото (или 0 для закрытия).
"""

import io
import os
import socket
import struct
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import zlib
import cv2
import numpy as np
from PIL import Image, ImageTk

DEFAULT_PORT = 5000
PHOTO_PORT = 5001


def decode_frame(payload: bytes):
    if not payload:
        return None
    if payload[0] == 1 and len(payload) > 5:
        try:
            w, h = struct.unpack("!HH", payload[1:5])
            raw = zlib.decompress(payload[5:])
            if len(raw) == w * h * 3:
                return np.frombuffer(raw, dtype=np.uint8).reshape((h, w, 3))
        except Exception:
            return None
        return None
    img = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is not None:
        return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    return None


class Receiver:
    def __init__(self, key, name, ip, port):
        self.key = key
        self.student_name = name
        self.ip = ip
        self.port = port
        self.frame = None
        self.fps_real = 0.0
        self.online = False
        self.last_error = ""
        self.lock = threading.Lock()
        self.running = True
        self.sock = None
        threading.Thread(target=self._loop, daemon=True).start()

    def _recv_exact(self, sock, n):
        buf = bytearray()
        while self.running and len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf) if len(buf) == n else None

    def _loop(self):
        while self.running:
            s = None
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(3.0)
                s.connect((self.ip, self.port))
                s.settimeout(2.0)
                self.sock = s
                with self.lock:
                    self.online = True
                    self.last_error = ""
                while self.running:
                    size_data = self._recv_exact(s, 4)
                    if not size_data:
                        break
                    size = struct.unpack("!I", size_data)[0]
                    if size <= 0 or size > 40_000_000:
                        break
                    payload = self._recv_exact(s, size)
                    if not payload:
                        break
                    rgb = decode_frame(payload)
                    if rgb is not None:
                        with self.lock:
                            self.frame = rgb
                            self.online = True
            except Exception as exc:
                with self.lock:
                    self.last_error = type(exc).__name__
                time.sleep(1.2)
            finally:
                with self.lock:
                    self.online = False
                self.sock = None
                if s:
                    try:
                        s.close()
                    except Exception:
                        pass

    def stop(self):
        self.running = False
        s = self.sock
        if s:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass


class DirectorApp:
    def __init__(self, root):
        self.root = root
        root.title("Radmin Monitor — Панель директора")
        root.geometry("1180x740")
        root.configure(bg="#121417")

        self.receivers = {}
        self.keys = []
        self.closing = False
        self.photo_refs = []

        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._tick()

    def _build_ui(self):
        top = tk.Frame(self.root, bg="#1b1f24", padx=10, pady=8)
        top.pack(fill=tk.X)

        tk.Label(top, text="Ученик:", bg="#1b1f24", fg="#e6edf3",
                 font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)
        self.combo = ttk.Combobox(top, values=[], state="readonly", width=26)
        self.combo.pack(side=tk.LEFT, padx=(6, 12))

        tk.Button(top, text="📷 Показать фото ученику",
                  command=self._send_photo_to_student,
                  bg="#7c3aed", fg="white", relief=tk.FLAT,
                  padx=10, pady=3).pack(side=tk.LEFT, padx=8)

        tk.Button(top, text="■ Стоп фото",
                  command=self._stop_photo_on_student,
                  bg="#dc2626", fg="white", relief=tk.FLAT,
                  padx=10, pady=3).pack(side=tk.LEFT, padx=4)

        tk.Button(top, text="Закрыть", command=self.on_close,
                  bg="#dc2626", fg="white", relief=tk.FLAT,
                  padx=10, pady=3).pack(side=tk.RIGHT)

        manual = tk.Frame(self.root, bg="#161a1f", padx=10, pady=6)
        manual.pack(fill=tk.X)

        tk.Label(manual, text="IP ученика (Radmin):", bg="#161a1f",
                 fg="#cbd5e1", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT)
        self.ip_entry = tk.Entry(manual, width=18, bg="#0f1216",
                                 fg="#f8fafc", relief=tk.FLAT)
        self.ip_entry.pack(side=tk.LEFT, padx=(6, 8), ipady=2)
        self.ip_entry.insert(0, "26.")
        self.ip_entry.bind("<Return>", lambda _e: self._add_manual_student())

        tk.Label(manual, text="Имя:", bg="#161a1f",
                 fg="#cbd5e1", font=("Segoe UI", 9)).pack(side=tk.LEFT)
        self.name_entry = tk.Entry(manual, width=18, bg="#0f1216",
                                   fg="#f8fafc", relief=tk.FLAT)
        self.name_entry.pack(side=tk.LEFT, padx=(6, 8), ipady=2)
        self.name_entry.bind("<Return>", lambda _e: self._add_manual_student())

        tk.Button(manual, text="Добавить", command=self._add_manual_student,
                  bg="#16a34a", fg="white", relief=tk.FLAT,
                  padx=10, pady=2).pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="Готов")
        tk.Label(self.root, textvariable=self.status_var,
                 bg="#121417", fg="#9ca3af", anchor="w",
                 padx=12, pady=4).pack(fill=tk.X, side=tk.BOTTOM)

        self.canvas = tk.Canvas(self.root, bg="#0b0d10", highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)

    def _add_manual_student(self):
        ip = self.ip_entry.get().strip()
        name = self.name_entry.get().strip() or ip
        if ip not in [r.ip for r in self.receivers.values()]:
            key = f"{name} ({ip})"
            self.receivers[key] = Receiver(key, name, ip, DEFAULT_PORT)
            self.keys = sorted(self.receivers.keys())
            self.combo["values"] = self.keys
        self.combo.set(f"{name} ({ip})")
        self.status_var.set(f"Добавлен {name} ({ip})")

    def _selected_receiver(self):
        key = self.combo.get()
        if key in self.receivers:
            return self.receivers[key]
        return None

    def _send_photo_to_student(self):
        rec = self._selected_receiver()
        if rec is None:
            messagebox.showwarning("Внимание", "Сначала выберите/добавьте ученика")
            return
        path = filedialog.askopenfilename(
            title="Выберите фото",
            filetypes=[("Изображения", "*.png *.jpg *.jpeg *.bmp *.gif *.webp"), ("Все", "*.*")]
        )
        if not path:
            return
        try:
            img = Image.open(path).convert("RGB")
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))
            return

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        jpeg = buf.getvalue()

        def send():
            try:
                s = socket.create_connection((rec.ip, PHOTO_PORT), timeout=5.0)
                s.sendall(struct.pack("!I", len(jpeg)) + jpeg)
                s.close()
                self.root.after(0, lambda: self.status_var.set(
                    f"Фото отправлено {rec.ip}:{PHOTO_PORT} ({os.path.basename(path)})"))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror(
                    "Ошибка отправки", f"{rec.ip}:{PHOTO_PORT}\n{e}"))

        threading.Thread(target=send, daemon=True).start()

    def _stop_photo_on_student(self):
        rec = self._selected_receiver()
        if rec is None:
            return

        def send():
            try:
                s = socket.create_connection((rec.ip, PHOTO_PORT), timeout=5.0)
                s.sendall(struct.pack("!I", 0))
                s.close()
                self.root.after(0, lambda: self.status_var.set(f"Отправлен Стоп фото {rec.ip}"))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror("Ошибка", str(e)))

        threading.Thread(target=send, daemon=True).start()

    def _fit_photo(self, rgb, box_w, box_h):
        ih, iw = rgb.shape[:2]
        scale = min(box_w / max(1, iw), box_h / max(1, ih))
        resized = Image.fromarray(rgb).resize(
            (max(1, int(iw * scale)), max(1, int(ih * scale))),
            Image.Resampling.BILINEAR
        )
        return ImageTk.PhotoImage(resized)

    def _tick(self):
        if self.closing:
            return
        w = max(200, self.canvas.winfo_width())
        h = max(200, self.canvas.winfo_height())
        self.canvas.delete("all")
        self.photo_refs.clear()

        rec = self._selected_receiver()
        if rec is not None:
            with rec.lock:
                frame = None if rec.frame is None else rec.frame.copy()
                online = rec.online
                fps_real = rec.fps_real
            if frame is not None:
                photo = self._fit_photo(frame, w - 20, h - 20)
                self.photo_refs.append(photo)
                self.canvas.create_image(w // 2, h // 2, image=photo)
            else:
                self.canvas.create_text(
                    w // 2, h // 2,
                    text=f"Подключение к {rec.student_name} ({rec.ip}:{rec.port})...",
                    fill="#9ca3af", font=("Segoe UI", 14)
                )
            self.status_var.set(f"{rec.student_name} ({rec.ip}) | "
                                f"{'ONLINE' if online else 'OFFLINE'} | {fps_real:.1f} FPS")
        else:
            self.canvas.create_text(
                w // 2, h // 2,
                text="Введите IP ученика и нажмите Добавить",
                fill="#9ca3af", font=("Segoe UI", 14)
            )
        self.root.after(33, self._tick)

    def on_close(self):
        if self.closing:
            return
        self.closing = True
        for r in self.receivers.values():
            r.stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    DirectorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
