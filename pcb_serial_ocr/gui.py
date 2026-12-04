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

from .station import box_to_pixels, default_box, load_state, save_state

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
        # serial box: the rectangle the operator places the serial number under (frame fractions)
        self.box_aspect = float((cfg.get("ui") or {}).get("box_aspect", 1.6))  # width / height
        self.box, enabled = load_state()
        self.use_box = tk.BooleanVar(value=enabled)
        self.setting_box = False
        self.drag = None             # (x0, y0, x1, y1) in frame pixels while drawing
        self._disp = None            # (scale, x offset, y offset) of the last preview

        root.title("PCB Serial OCR - test")
        root.geometry("1400x820")
        root.minsize(1000, 600)

        # ---- left: image -------------------------------------------------
        left = ttk.Frame(root, padding=8)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        # The preview lives in a frame that does NOT resize to its content; otherwise each new
        # frame is sized to the label, the label grows to fit it, and the window keeps expanding.
        self.view_box = tk.Frame(left, background="#222")
        self.view_box.pack(fill=tk.BOTH, expand=True)
        self.view_box.pack_propagate(False)
        self.view = tk.Label(self.view_box, background="#222", foreground="#ddd", text="Starting camera...",
                             font=("Segoe UI", 14), borderwidth=0, highlightthickness=0)
        self.view.pack(fill=tk.BOTH, expand=True)
        self.view.bind("<ButtonPress-1>", self._drag_start)
        self.view.bind("<B1-Motion>", self._drag_move)
        self.view.bind("<ButtonRelease-1>", self._drag_end)

        bar = ttk.Frame(left, padding=(0, 8, 0, 0))
        bar.pack(fill=tk.X)
        ttk.Label(bar, text="Camera").pack(side=tk.LEFT)
        self.cam_index = tk.IntVar(value=int(cfg.get("camera", {}).get("index", 0)))
        ttk.Spinbox(bar, from_=0, to=9, width=3, textvariable=self.cam_index,
                    command=self.open_camera).pack(side=tk.LEFT, padx=(4, 12))
        self.cam_info = ttk.Label(bar, text="")
        self.cam_info.pack(side=tk.LEFT)
        ttk.Checkbutton(bar, text="Read only inside box", variable=self.use_box,
                        command=self._box_toggled).pack(side=tk.LEFT, padx=(16, 4))
        ttk.Button(bar, text="Set Box", command=self.start_set_box).pack(side=tk.LEFT, padx=4)
        ttk.Button(bar, text="Reset Box", command=self.reset_box).pack(side=tk.LEFT)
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
            reader = factory()
            reader.placement_box = self._active_box()
            self.reader = reader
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
                if self.box is None:  # first run: start with a box in the middle
                    self._apply_box(default_box(frame.shape[1], frame.shape[0], self.box_aspect))
                if self.frozen is None:
                    self._show(frame, overlay=True)
        self.root.after(30, self._tick)

    def _show(self, bgr: np.ndarray, overlay: bool = False):
        vw, vh = max(self.view_box.winfo_width(), 200), max(self.view_box.winfo_height(), 200)
        h, w = bgr.shape[:2]
        s = min(vw / w, vh / h)
        small = cv2.resize(bgr, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
        # the label centres the image; remember where, to map mouse clicks to frame pixels
        self._disp = (s, (vw - small.shape[1]) / 2, (vh - small.shape[0]) / 2)
        if overlay:
            self._draw_box(small, s, w, h)
        img = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)))
        self.view.config(image=img, text="")
        self.view.image = img

    def _draw_box(self, small, s, w, h):
        if self.drag is not None:
            x0, y0, x1, y1 = self.drag
            cv2.rectangle(small, (int(x0 * s), int(y0 * s)), (int(x1 * s), int(y1 * s)), (0, 200, 255), 2)
        elif self.box and self.use_box.get():
            bx, by, bw, bh = box_to_pixels(self.box, w, h)
            p0, p1 = (int(bx * s), int(by * s)), (int((bx + bw) * s), int((by + bh) * s))
            # dim everything outside the box: only what is inside gets read
            inside = small[p0[1]:p1[1], p0[0]:p1[0]].copy()
            small[:] = (small * 0.45).astype(np.uint8)
            small[p0[1]:p1[1], p0[0]:p1[0]] = inside
            cv2.rectangle(small, p0, p1, (0, 220, 0), 2)
            cv2.putText(small, "Place serial number inside", (p0[0], max(18, p0[1] - 8)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 220, 0), 2, cv2.LINE_AA)

    # ---- serial box ----------------------------------------------------------
    def _active_box(self):
        return self.box if self.use_box.get() else None

    def _box_toggled(self):
        self._apply_box(self.box)
        self._set_status("", "Reading only inside the box" if self.use_box.get() else "Reading the whole board")

    def start_set_box(self):
        if self.busy:
            return
        if self.frame is None:
            self._set_status("NOT_FOUND", "Set Box needs the live camera")
            return
        self.back_to_live()
        self.use_box.set(True)
        self.setting_box = True
        self._set_status("", "Drag a box over the serial - keep it snug")

    def reset_box(self):
        if self.frame is None:
            return
        self.setting_box, self.drag = False, None
        self._apply_box(default_box(self.frame.shape[1], self.frame.shape[0], self.box_aspect))
        self._set_status("", "Box reset to the middle of the view")

    def _to_frame(self, e):
        if self._disp is None or self.frame is None:
            return None
        s, ox, oy = self._disp
        h, w = self.frame.shape[:2]
        return (float(np.clip((e.x - ox) / s, 0, w - 1)), float(np.clip((e.y - oy) / s, 0, h - 1)))

    def _drag_start(self, e):
        if self.setting_box and (p := self._to_frame(e)):
            self.drag = (*p, *p)

    def _drag_move(self, e):
        if self.setting_box and self.drag and (p := self._to_frame(e)):
            # keep the box shape (box_aspect wide : 1 tall), limited by the frame edge
            x0, y0 = self.drag[0], self.drag[1]
            h, w = self.frame.shape[:2]
            dx, dy = p[0] - x0, p[1] - y0
            sx, sy = (1 if dx >= 0 else -1), (1 if dy >= 0 else -1)
            room_x = (w - 1 - x0) if sx > 0 else x0
            room_y = (h - 1 - y0) if sy > 0 else y0
            a = self.box_aspect
            bh = min(max(abs(dy), abs(dx) / a), room_y, room_x / a)
            self.drag = (x0, y0, x0 + sx * a * bh, y0 + sy * bh)

    def _drag_end(self, e):
        if not (self.setting_box and self.drag):
            return
        x0, y0, x1, y1 = self.drag
        self.setting_box, self.drag = False, None
        h, w = self.frame.shape[:2]
        x0, x1 = sorted((x0, x1)); y0, y1 = sorted((y0, y1))
        if (x1 - x0) < 0.04 * h:
            self._set_status("NOT_FOUND", "Box too small - press Set Box and drag again")
            return
        self._apply_box([x0 / w, y0 / h, (x1 - x0) / w, (y1 - y0) / h])
        self._set_status("", "Box saved - place the serial number inside the green box")

    def _apply_box(self, box):
        self.box = box
        save_state(box, self.use_box.get())
        self.cfg.setdefault("pipeline", {})["placement_box"] = self._active_box()
        if self.reader is not None:
            self.reader.placement_box = self._active_box()

    # ---- actions -----------------------------------------------------------
    def take_photo(self):
        if self.busy or self.reader is None or self.frame is None or self.setting_box:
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
