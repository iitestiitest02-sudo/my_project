import ctypes
from ctypes import wintypes
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import zlib

HOST = "0.0.0.0"
PORT = 50555
DISCOVERY_PORT = 50556
STUDENT_NAME = os.environ.get("STUDENT_NAME", socket.gethostname())
DISCOVERY_TARGET = "<broadcast>"
SCALE_DIV = 2

WATCHDOG_FLAG = "--worker"
SUPERVISOR_FLAG = "--supervisor"


def hide_console():
    if sys.platform != "win32":
        return
    try:
        k32 = ctypes.windll.kernel32
        u32 = ctypes.windll.user32
        hwnd = k32.GetConsoleWindow()
        if hwnd:
            u32.ShowWindow(hwnd, 0)  # SW_HIDE
        k32.FreeConsole()
    except Exception:
        pass


def find_pythonw() -> str:
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    pyw = os.path.join(exe_dir, "pythonw.exe")
    if os.path.exists(pyw):
        return pyw
    return sys.executable


def spawn_detached(args):
    creationflags = 0
    if sys.platform == "win32":
        creationflags = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW
        )
    subprocess.Popen(
        args,
        creationflags=creationflags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def acquire_single_instance_mutex(name: str):
    if sys.platform != "win32":
        return None
    k32 = ctypes.windll.kernel32
    handle = k32.CreateMutexW(None, False, name)
    ERROR_ALREADY_EXISTS = 183
    if k32.GetLastError() == ERROR_ALREADY_EXISTS:
        return None
    return handle


def install_autostart():
    """Создаёт ярлык в папке автозагрузки Windows (shell:startup)."""
    if sys.platform != "win32":
        return
    try:
        startup_dir = os.path.join(
            os.environ["APPDATA"],
            "Microsoft", "Windows", "Start Menu", "Programs", "Startup"
        )
        os.makedirs(startup_dir, exist_ok=True)
        shortcut_path = os.path.join(startup_dir, "RadminStudentAgent.lnk")

        if getattr(sys, "frozen", False):
            target = sys.executable
            arguments = SUPERVISOR_FLAG
            working_dir = os.path.dirname(sys.executable)
        else:
            target = find_pythonw()
            arguments = f'"{os.path.abspath(__file__)}" {SUPERVISOR_FLAG}'
            working_dir = os.path.dirname(os.path.abspath(__file__))

        # Создаём .lnk через PowerShell (без сторонних библиотек)
        ps_script = (
            f'$WshShell = New-Object -ComObject WScript.Shell; '
            f'$Shortcut = $WshShell.CreateShortcut("{shortcut_path}"); '
            f'$Shortcut.TargetPath = "{target}"; '
            f'$Shortcut.Arguments = \'{arguments}\'; '
            f'$Shortcut.WorkingDirectory = "{working_dir}"; '
            f'$Shortcut.WindowStyle = 7; '
            f'$Shortcut.Save()'
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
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


def capture_screen_zlib(scale_div: int = 2) -> bytes:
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

    compressed = zlib.compress(bytes(rgb), level=1)
    header = struct.pack("!BHH", 1, dst_w, dst_h)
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


def run_worker():
    hide_console()
    _mutex = acquire_single_instance_mutex("Global\\RadminStudentWorkerMutex")
    if _mutex is None:
        return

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


def run_supervisor():
    hide_console()
    _mutex = acquire_single_instance_mutex("Global\\RadminStudentSupervisorMutex")
    if _mutex is None:
        return

    while True:
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, WATCHDOG_FLAG]
        else:
            cmd = [find_pythonw(), os.path.abspath(__file__), WATCHDOG_FLAG]

        proc = subprocess.Popen(
            cmd,
            creationflags=(subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS)
            if sys.platform == "win32"
            else 0,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc.wait()
        time.sleep(1.5)


def main():
    if WATCHDOG_FLAG in sys.argv:
        run_worker()
        return

    if SUPERVISOR_FLAG in sys.argv:
        run_supervisor()
        return

    # Первый запуск: ставим автозагрузку, отвязываем супервизор и мгновенно выходим
    install_autostart()
    if getattr(sys, "frozen", False):
        spawn_detached([sys.executable, SUPERVISOR_FLAG])
    else:
        spawn_detached([find_pythonw(), os.path.abspath(__file__), SUPERVISOR_FLAG])
    os._exit(0)


if __name__ == "__main__":
    main()
