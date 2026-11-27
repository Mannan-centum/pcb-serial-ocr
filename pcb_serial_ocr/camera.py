"""USB (UVC) webcam capture via OpenCV DirectShow — used for the iBall Phocus 40A."""
from __future__ import annotations

import cv2


def list_cameras(max_index: int = 6) -> list[tuple[int, int, int]]:
    found = []
    for i in range(max_index):
        cap = cv2.VideoCapture(i, cv2.CAP_DSHOW)
        if cap.isOpened():
            ok, frame = cap.read()
            if ok:
                found.append((i, frame.shape[1], frame.shape[0]))
        cap.release()
    return found


class Camera:
    def __init__(self, cfg: dict):
        self.index = int(cfg.get("index", 0))
        self.cap = cv2.VideoCapture(self.index, cv2.CAP_DSHOW)
        if not self.cap.isOpened():
            raise RuntimeError(f"Cannot open camera index {self.index} (try `python -m pcb_serial_ocr cameras`)")
        # MJPG is needed for 4K over USB; must be set before the resolution
        self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(cfg.get("width", 3840)))
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(cfg.get("height", 2160)))
        if "autofocus" in cfg:
            self.cap.set(cv2.CAP_PROP_AUTOFOCUS, 1 if cfg["autofocus"] else 0)
        if cfg.get("focus") is not None:
            self.cap.set(cv2.CAP_PROP_FOCUS, float(cfg["focus"]))
        if cfg.get("exposure") is not None:
            self.cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.25)  # DirectShow: manual
            self.cap.set(cv2.CAP_PROP_EXPOSURE, float(cfg["exposure"]))
        for _ in range(int(cfg.get("warmup_frames", 10))):
            self.cap.read()
        ok, frame = self.cap.read()
        if not ok:
            raise RuntimeError("Camera opened but returned no frame")
        self.width, self.height = frame.shape[1], frame.shape[0]

    def read(self):
        ok, frame = self.cap.read()
        return frame if ok else None

    def settings(self) -> str:
        return f"camera {self.index}: {self.width}x{self.height}"

    def release(self):
        self.cap.release()
