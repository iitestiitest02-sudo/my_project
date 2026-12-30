import ctypes
import socket
import struct
import sys
import threading
import time
import cv2
import mss
import numpy as np

HOST = "0.0.0.0"
PORT = 50555
DISCOVERY_PORT = 50556
STUDENT_NAME = "Ученик_1"

# Если broadcast в твоей комнате Radmin не доходит, впиши сюда IP ПК директора из Radmin
DISCOVERY_TARGET = "<broadcast>"


def hide_console():
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            user32.ShowWindow(hwnd, 0)  # SW_HIDE
        kernel32.FreeConsole()
    except Exception:
        pass


class StreamState:
    def __init__(self):
        self.fps = 30
        self.active = True
        self.lock = threading.Lock()


def discovery_beacon(state: StreamState):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(1.0)

    payload = f"RADMIN_STUDENT|{STUDENT_NAME}|{PORT}".encode("utf-8")
    while state.active:
        try:
            sock.sendto(payload, (DISCOVERY_TARGET, DISCOVERY_PORT))
        except OSError:
            pass
        time.sleep(2.0)

    sock.close()


def handle_client(conn: socket.socket, addr, state: StreamState):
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
                    msg = data.decode("utf-8", errors="ignore").strip()
                    if msg.startswith("FPS:"):
                        val = int(msg.split(":", 1)[1])
                        if val in (15, 30, 60):
                            with state.lock:
                                state.fps = val
            except Exception:
                pass

        threading.Thread(target=recv_commands, daemon=True).start()

        with mss.mss() as sct:
            monitor = sct.monitors[1]
            while state.active:
                with state.lock:
                    target_fps = state.fps

                t0 = time.perf_counter()
                raw = np.array(sct.grab(monitor))
                frame = cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)

                quality = 65 if target_fps >= 60 else 75
                ok, enc = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
                if not ok:
                    continue

                jpg = enc.tobytes()
                conn.sendall(struct.pack("!I", len(jpg)) + jpg)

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
    server.listen(5)

    try:
        while True:
            conn, addr = server.accept()
            threading.Thread(target=handle_client, args=(conn, addr, state), daemon=True).start()
    except KeyboardInterrupt:
        state.active = False
        server.close()


if __name__ == "__main__":
    main()
