"""Fake camera app: implements docs/sigma-interface.md without a camera or OCR.

Use it to build and test the SigmaEms linking form before the real camera app is ready.
Standard library only, so it runs on any Windows PC with Python 3.8+ and needs no install.

    python tools\\fake_camera_app.py                 # a window asks you what to answer (default)
    python tools\\fake_camera_app.py --mode ok       # always OK with a new random number
    python tools\\fake_camera_app.py --mode check    # CHECK with two alternatives
    python tools\\fake_camera_app.py --mode ok --engraved 22601276D-902   # fixed number
    python tools\\fake_camera_app.py --mode ok --delay 3                  # simulate read time

Modes: ask, ok, check, not_found, cancelled, error, busy.
Like the real app, it listens on 127.0.0.1:(base port + Windows session ID).
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import random
import socket
import string
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

INTERFACE_VERSION = "1.0"
DEFAULT_BASE_PORT = 47100
STATUSES = ("OK", "CHECK", "NOT_FOUND", "CANCELLED", "BUSY", "ERROR")


def windows_session_id() -> int:
    """Session of this process (same value Sigma gets from Process.SessionId)."""
    if os.name != "nt":
        return 0
    import ctypes
    sid = ctypes.c_ulong(0)
    if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
        return int(sid.value)
    return 0


def normalise(s: str) -> str:
    return "".join((s or "").split()).upper()


def random_engraved() -> str:
    """Random number in the EOS shape (N5 X3 A1 "-" N3-4), so repeated tests don't collide."""
    alnum = string.ascii_uppercase + string.digits
    return ("".join(random.choices(string.digits, k=5)) + "".join(random.choices(alnum, k=3))
            + random.choice(string.ascii_uppercase) + "-"
            + "".join(random.choices(string.digits, k=random.choice((3, 4)))))


def look_alike(s: str) -> str:
    """One plausible OCR confusion of s, for CHECK alternatives."""
    swaps = {"0": "O", "O": "0", "1": "I", "I": "1", "8": "B", "B": "8", "5": "S", "S": "5", "2": "Z"}
    idx = [i for i, c in enumerate(s) if c in swaps]
    if not idx:
        return s[:-1] + ("1" if s[-1:] != "1" else "7")
    i = random.choice(idx)
    return s[:i] + swaps[s[i]] + s[i + 1:]


class ScanState:
    """One scan at a time, like the real app."""

    def __init__(self):
        self.lock = threading.Lock()
        self.busy = False
        self.cancel_event = threading.Event()


class Handler(BaseHTTPRequestHandler):
    server_version = "FakeCameraApp/" + INTERFACE_VERSION

    # -- plumbing -------------------------------------------------------------------------
    def _send(self, code: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b"{}"
            obj = json.loads(body.decode("utf-8") or "{}")
            return obj if isinstance(obj, dict) else None
        except (ValueError, UnicodeDecodeError):
            return None

    def log_message(self, fmt, *args):  # quieter, timestamped console log
        print(time.strftime("%H:%M:%S"), self.address_string(), fmt % args, flush=True)

    # -- endpoints ------------------------------------------------------------------------
    def do_GET(self):
        if self.path.rstrip("/") == "/health":
            self._send(200, {"ready": True, "version": INTERFACE_VERSION, "app": "fake-camera-app",
                             "session_id": self.server.session_id, "camera": "ok", "message": ""})
        else:
            self._send(404, {"error": "unknown path"})

    def do_POST(self):
        path = self.path.rstrip("/")
        if path == "/cancel":
            st: ScanState = self.server.state
            was_busy = st.busy
            if was_busy:
                st.cancel_event.set()
            self._send(200, {"cancelled": was_busy})
            return
        if path != "/scan":
            self._send(404, {"error": "unknown path"})
            return

        req = self._read_json()
        if req is None:
            self._send(400, {"error": "body must be a JSON object"})
            return
        missing = [k for k in ("request_id", "format_type", "format") if not str(req.get(k) or "").strip()]
        if missing:
            self._send(400, {"error": "missing field(s): " + ", ".join(missing)})
            return

        reply = {"request_id": str(req["request_id"]), "status": "ERROR", "engraved": "",
                 "alternatives": [], "score": 0.0, "message": ""}
        if req["format_type"] not in ("slots", "sigma"):
            reply["message"] = f"unknown format_type {req['format_type']!r} (use 'slots' or 'sigma')"
            self._send(200, reply)
            return
        try:
            timeout_s = max(5, min(120, int(req.get("timeout_s") or 30)))
        except (TypeError, ValueError):
            timeout_s = 30

        st: ScanState = self.server.state
        with st.lock:
            if st.busy:
                reply.update(status="BUSY", message="another scan is in progress")
                self._send(200, reply)
                return
            st.busy = True
            st.cancel_event.clear()
        try:
            reply.update(self.server.answer(req, timeout_s, st.cancel_event))
        finally:
            st.busy = False

        reply["engraved"] = normalise(reply["engraved"]) if reply["status"] in ("OK", "CHECK") else ""
        reply["alternatives"] = [a for a in dict.fromkeys(normalise(a) for a in reply["alternatives"])
                                 if a and a != reply["engraved"]] if reply["status"] == "CHECK" else []
        print(f"   -> {reply['status']} {reply['engraved']} {reply['alternatives'] or ''} {reply['message']}",
              flush=True)
        self._send(200, reply)


class FakeCameraServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets two programs share a port silently, so never use it.
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, addr, args, session_id, ui_queue):
        super().__init__(addr, Handler)
        self.args = args
        self.session_id = session_id
        self.state = ScanState()
        self.ui_queue = ui_queue

    def answer(self, req: dict, timeout_s: int, cancel: threading.Event) -> dict:
        a = self.args
        if a.mode == "ask":
            return self._ask_operator(req, timeout_s, cancel)
        # automatic modes: wait the simulated read time (cancellable), then answer
        if cancel.wait(a.delay):
            return {"status": "CANCELLED"}
        number = a.engraved or random_engraved()
        if a.mode == "ok":
            return {"status": "OK", "engraved": number, "score": 0.97}
        if a.mode == "check":
            return {"status": "CHECK", "engraved": number, "score": 0.62,
                    "alternatives": [look_alike(number), look_alike(number)]}
        if a.mode == "not_found":
            return {"status": "NOT_FOUND", "message": "no number matching the format was found"}
        if a.mode == "cancelled":
            return {"status": "CANCELLED", "message": "operator closed the camera window"}
        if a.mode == "busy":
            return {"status": "BUSY", "message": "another scan is in progress"}
        return {"status": "ERROR", "message": "camera not found (simulated)"}

    def _ask_operator(self, req: dict, timeout_s: int, cancel: threading.Event) -> dict:
        """Hand the request to the window thread and wait for a button, cancel or timeout."""
        done = threading.Event()
        box: dict = {}
        self.ui_queue.put((req, timeout_s, cancel, done, box))
        deadline = time.monotonic() + timeout_s
        while not done.wait(0.1):
            if time.monotonic() > deadline:
                cancel.set()  # tells the window to close
                done.wait(2)
                return {"status": "NOT_FOUND", "message": f"timed out after {timeout_s} s"}
        return box or {"status": "ERROR", "message": "window closed without an answer"}


def run_window_loop(ui_queue: queue.Queue, session_id: int, port: int) -> None:
    """Main-thread Tk loop: shows one small 'camera' window per /scan in ask mode."""
    import tkinter as tk

    root = tk.Tk()
    root.title(f"Fake camera app - session {session_id}, port {port}")
    tk.Label(root, text="Waiting for scan requests from Sigma...\nClose this window to stop.",
             padx=20, pady=12).pack()
    root.geometry("380x80")

    def open_dialog(req, timeout_s, cancel, done, box):
        win = tk.Toplevel(root)
        win.title("Fake camera - answer Sigma")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        info = (f"Product: {req.get('product') or '-'}\n"
                f"Format ({req['format_type']}): {req['format']}\n"
                f"Times out in {timeout_s} s")
        tk.Label(win, text=info, justify="left", padx=12, pady=8).pack(anchor="w")
        frm = tk.Frame(win, padx=12)
        frm.pack(fill="x")
        tk.Label(frm, text="Engraved number:").grid(row=0, column=0, sticky="w")
        num = tk.StringVar(value=random_engraved())
        ent = tk.Entry(frm, textvariable=num, width=26, font=("Consolas", 12))
        ent.grid(row=0, column=1, padx=6)
        ent.focus_set()
        ent.select_range(0, "end")
        tk.Button(frm, text="New random", command=lambda: num.set(random_engraved())).grid(row=0, column=2)

        def finish(result: dict):
            if not done.is_set():
                box.update(result)
                done.set()
            win.destroy()

        btns = tk.Frame(win, padx=12, pady=10)
        btns.pack(fill="x")
        actions = [
            ("OK", lambda: finish({"status": "OK", "engraved": num.get(), "score": 0.97})),
            ("CHECK", lambda: finish({"status": "CHECK", "engraved": num.get(), "score": 0.62,
                                      "alternatives": [look_alike(normalise(num.get()))]})),
            ("NOT FOUND", lambda: finish({"status": "NOT_FOUND", "message": "no number found (simulated)"})),
            ("ERROR", lambda: finish({"status": "ERROR", "message": "camera not found (simulated)"})),
            ("Cancel", lambda: finish({"status": "CANCELLED", "message": "operator closed the camera window"})),
        ]
        for i, (label, cmd) in enumerate(actions):
            tk.Button(btns, text=label, width=11, command=cmd).grid(row=0, column=i, padx=2)
        win.bind("<Return>", lambda e: actions[0][1]())
        win.bind("<Escape>", lambda e: actions[-1][1]())
        win.protocol("WM_DELETE_WINDOW", actions[-1][1])

        def watch_cancel():  # /cancel from Sigma, or the server's timeout
            if cancel.is_set() and win.winfo_exists():
                finish({"status": "CANCELLED", "message": "cancelled by Sigma"})
            elif win.winfo_exists():
                win.after(100, watch_cancel)
        watch_cancel()
        win.lift()
        win.focus_force()

    def poll():
        try:
            while True:
                open_dialog(*ui_queue.get_nowait())
        except queue.Empty:
            pass
        root.after(100, poll)

    poll()
    root.mainloop()


def main() -> int:
    ap = argparse.ArgumentParser(description="Fake camera app implementing docs/sigma-interface.md")
    ap.add_argument("--mode", default="ask", choices=["ask", "ok", "check", "not_found", "cancelled", "error", "busy"])
    ap.add_argument("--engraved", default="", help="fixed number for automatic modes (default: random each scan)")
    ap.add_argument("--delay", type=float, default=1.0, help="simulated read time in automatic modes (s)")
    ap.add_argument("--base-port", type=int, default=DEFAULT_BASE_PORT)
    ap.add_argument("--port", type=int, default=0, help="override the port (default: base port + session ID)")
    args = ap.parse_args()

    session_id = windows_session_id()
    port = args.port or args.base_port + session_id
    ui_queue: queue.Queue = queue.Queue()
    try:
        server = FakeCameraServer(("127.0.0.1", port), args, session_id, ui_queue)
    except OSError as e:
        print(f"Cannot listen on 127.0.0.1:{port} ({e}).\n"
              f"Another camera app (real or fake) is probably already running in this session.", file=sys.stderr)
        return 1

    print(f"Fake camera app (interface v{INTERFACE_VERSION}) mode={args.mode}\n"
          f"Listening on http://127.0.0.1:{port}  (base {args.base_port} + session {session_id})\n"
          f"Ctrl+C{' or close the window' if args.mode == 'ask' else ''} to stop.", flush=True)

    if args.mode == "ask":
        threading.Thread(target=server.serve_forever, daemon=True).start()
        run_window_loop(ui_queue, session_id, port)
        server.shutdown()
    else:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
