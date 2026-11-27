"""Small test frontend: live camera preview, Take Photo -> OCR -> show text.

python -m pcb_serial_ocr gui
"""
from __future__ import annotations

import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

STATUS_COLORS = {"OK": "#1f8a3b", "AMBIGUOUS": "#c77700", "NOT_FOUND": "#b3261e", "": "#555555"}


class OcrTestApp:
    def __init__(self, root: tk.Tk, cfg: dict, reader_factory):
        self.root = root
        self.cfg = cfg
        self.reader = None
        self.cap = None
        self.frame = None            # latest full-res camera frame
        self.frozen = None           # annotated image being shown after a read
        self.busy = False
        self.running = True

        root.title("PCB Serial OCR - test")
        root.geometry("1400x820")
        root.minsize(1000, 600)

        # ---- left: image -------------------------------------------------
        left = ttk.Frame(root, padding=8)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.view = tk.Label(left, background="#222", foreground="#ddd", text="Starting camera...",
                             font=("Segoe UI", 14))
        self.view.pack(fill=tk.BOTH, expand=True)

        bar = ttk.Frame(left, padding=(0, 8, 0, 0))
        bar.pack(fill=tk.X)
        ttk.Label(bar, text="Camera").pack(side=tk.LEFT)
        self.cam_index = tk.IntVar(value=int(cfg.get("camera", {}).get("index", 0)))
        ttk.Spinbox(bar, from_=0, to=9, width=3, textvariable=self.cam_index,
                    command=self.open_camera).pack(side=tk.LEFT, padx=(4, 12))
        self.cam_info = ttk.Label(bar, text="")
        self.cam_info.pack(side=tk.LEFT)
        ttk.Button(bar, text="Open Image...", command=self.open_image).pack(side=tk.RIGHT)
        self.live_btn = ttk.Button(bar, text="Back to Live", command=self.back_to_live, state=tk.DISABLED)
        self.live_btn.pack(side=tk.RIGHT, padx=6)
        self.shot_btn = tk.Button(bar, text="  Take Photo  ", font=("Segoe UI", 13, "bold"),
                                  bg="#1565c0", fg="white", activebackground="#0d47a1",
                                  state=tk.DISABLED, command=self.take_photo)
        self.shot_btn.pack(side=tk.RIGHT, padx=6)
        root.bind("<space>", lambda e: self.take_photo())

        # ---- right: results ------------------------------------------------
        right = ttk.Frame(root, padding=8, width=380)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)
        self.status = tk.Label(right, text="Loading OCR models...", font=("Segoe UI", 13, "bold"),
                               fg="white", bg=STATUS_COLORS[""], anchor="w", padx=10, pady=6)
        self.status.pack(fill=tk.X)
        ttk.Label(right, text="Serial number", font=("Segoe UI", 10)).pack(anchor="w", pady=(14, 0))
        self.serial_var = tk.StringVar(value="-")
        serial = ttk.Entry(right, textvariable=self.serial_var, font=("Consolas", 22, "bold"), state="readonly")
        serial.pack(fill=tk.X)
        self.meta = ttk.Label(right, text="", font=("Segoe UI", 10))
        self.meta.pack(anchor="w", pady=(6, 0))
        ttk.Button(right, text="Copy serial", command=self.copy_serial).pack(anchor="w", pady=6)
        ttk.Label(right, text="All text found (confidence · text)", font=("Segoe UI", 10)).pack(anchor="w", pady=(12, 2))
        self.lines = tk.Text(right, font=("Consolas", 10), height=20, wrap="none")
        self.lines.pack(fill=tk.BOTH, expand=True)

        root.protocol("WM_DELETE_WINDOW", self.close)
        threading.Thread(target=self._load_reader, args=(reader_factory,), daemon=True).start()
        self.open_camera()
        self._tick()

    # ---- setup -------------------------------------------------------------
    def _load_reader(self, factory):
        try:
            self.reader = factory()
            self.root.after(0, lambda: self._set_status("", "Ready - press Take Photo (or SPACE)"))
            self.root.after(0, self._update_button)
        except Exception as e:
            self.root.after(0, lambda: self._set_status("NOT_FOUND", f"OCR load failed: {e}"))

    def open_camera(self):
        if self.cap is not None:
            self.cap.release()
        c = self.cfg.get("camera", {})
        idx = self.cam_index.get()
        cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW)
        if not cap.isOpened():
            self.cap = None
            self.cam_info.config(text=f"camera {idx} not found")
            self.view.config(image="", text=f"No camera at index {idx}.\nTry another index, or use Open Image.")
            self._update_button()
            return
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(c.get("width", 3840)))
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(c.get("height", 2160)))
        self.cap = cap
        w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        self.cam_info.config(text=f"camera {idx}: {w}x{h}" + ("" if w >= 3840 else "  (not 4K!)"))
        self._update_button()

    def _update_button(self):
        ok = self.reader is not None and self.cap is not None and not self.busy
        self.shot_btn.config(state=tk.NORMAL if ok else tk.DISABLED)

    # ---- loop --------------------------------------------------------------
    def _tick(self):
        if not self.running:
            return
        if self.cap is not None:
            ok, frame = self.cap.read()
            if ok:
                self.frame = frame
                if self.frozen is None:
                    self._show(frame)
        self.root.after(30, self._tick)

    def _show(self, bgr: np.ndarray):
        vw, vh = max(self.view.winfo_width(), 200), max(self.view.winfo_height(), 200)
        h, w = bgr.shape[:2]
        s = min(vw / w, vh / h)
        small = cv2.resize(bgr, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
        img = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)))
        self.view.config(image=img, text="")
        self.view.image = img

    # ---- actions -----------------------------------------------------------
    def take_photo(self):
        if self.busy or self.reader is None or self.frame is None:
            return
        self._run(self.frame.copy())

    def open_image(self):
        if self.busy or self.reader is None:
            return
        p = filedialog.askopenfilename(filetypes=[("Images", "*.jpg *.jpeg *.png *.bmp *.tif *.tiff")])
        if not p:
            return
        img = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            self._set_status("NOT_FOUND", f"Cannot open {Path(p).name}")
            return
        self._run(img)

    def back_to_live(self):
        self.frozen = None
        self.live_btn.config(state=tk.DISABLED)
        self._set_status("", "Ready - press Take Photo (or SPACE)")

    def _run(self, img: np.ndarray):
        from .recorder import annotate

        self.busy = True
        self._update_button()
        self.frozen = img
        self._show(img)
        self._set_status("", "Reading...")
        self.serial_var.set("...")
        self.meta.config(text="")
        self.lines.delete("1.0", tk.END)

        def work():
            try:
                out = self.reader.read(img)
                vis = annotate(img, out)
                self.root.after(0, lambda: self._done(out, vis))
            except Exception as e:
                self.root.after(0, lambda: self._failed(e))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, out, vis):
        self.busy = False
        self.frozen = vis
        self._show(vis)
        self.live_btn.config(state=tk.NORMAL)
        r = out.result
        label = {"OK": "SERIAL FOUND", "AMBIGUOUS": "CHECK - confirm against board",
                 "NOT_FOUND": "NO SERIAL FOUND"}[r.status]
        self._set_status(r.status, label)
        self.serial_var.set(r.best.serial if r.best else "-")
        meta = []
        if r.best:
            if r.best.extras.get("date_code"):
                meta.append(f"date code {r.best.extras['date_code']}")
            meta.append(f"{r.best.votes} read{'s' if r.best.votes != 1 else ''} agree")
            meta.append(f"score {r.best.score:.2f}")
            if r.best.corrections:
                meta.append(f"{r.best.corrections} char fixed")
        meta.append(f"{out.seconds:.1f}s")
        if r.alternatives:
            meta.append("alt: " + ", ".join(c.serial for c in r.alternatives[:3]))
        self.meta.config(text="   ".join(meta))
        for ln in sorted(out.lines, key=lambda l: (round(float(l.center[1]) / 40), float(l.center[0]))):
            self.lines.insert(tk.END, f"{ln.score:.2f}  {ln.text}\n")
        self._update_button()

    def _failed(self, e):
        self.busy = False
        self._set_status("NOT_FOUND", f"Error: {e}")
        self.serial_var.set("-")
        self.live_btn.config(state=tk.NORMAL)
        self._update_button()

    def copy_serial(self):
        s = self.serial_var.get()
        if s and s not in ("-", "..."):
            self.root.clipboard_clear()
            self.root.clipboard_append(s)

    def _set_status(self, status: str, text: str):
        self.status.config(text=text, bg=STATUS_COLORS.get(status, STATUS_COLORS[""]))

    def close(self):
        self.running = False
        if self.cap is not None:
            self.cap.release()
        self.root.destroy()


def run_gui(cfg: dict, reader_factory):
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except tk.TclError:
        pass
    OcrTestApp(root, cfg, reader_factory)
    root.mainloop()
