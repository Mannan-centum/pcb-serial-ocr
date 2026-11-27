"""Saves each read: CSV row + full frame + annotated frame + crop of the serial text.

The serial crops double as training data if the recogniser ever needs fine-tuning.
"""
from __future__ import annotations

import csv
import os
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .pipeline import PipelineOutput

COLORS = {"OK": (60, 180, 60), "AMBIGUOUS": (0, 170, 255), "NOT_FOUND": (40, 40, 220)}
FIELDS = ["timestamp", "station", "status", "serial", "date_code", "format", "score",
          "corrections", "raw_text", "alternatives", "seconds", "image", "annotated", "crop"]


def annotate(img: np.ndarray, out: PipelineOutput, show_all_lines: bool = True) -> np.ndarray:
    vis = img.copy()
    thick = max(2, img.shape[1] // 800)
    if out.roi:
        x, y, w, h = out.roi
        cv2.rectangle(vis, (x, y), (x + w, y + h), (200, 200, 200), thick)
    if show_all_lines:
        for ln in out.lines:
            cv2.polylines(vis, [ln.box.astype(np.int32)], True, (255, 160, 0), max(1, thick // 2))
    res = out.result
    color = COLORS[res.status]
    if res.best is not None:
        cv2.polylines(vis, [res.best.box.astype(np.int32)], True, color, thick * 2)
    label = f"{res.status}: {res.best.serial}" if res.best else res.status
    if res.best and res.best.extras.get("date_code"):
        label += f"  (date {res.best.extras['date_code']})"
    banner_h = max(40, img.shape[0] // 18)
    cv2.rectangle(vis, (0, 0), (img.shape[1], banner_h), color, -1)
    cv2.putText(vis, label, (banner_h // 3, int(banner_h * 0.72)), cv2.FONT_HERSHEY_SIMPLEX,
                banner_h / 45, (255, 255, 255), max(2, banner_h // 25), cv2.LINE_AA)
    return vis


def crop_box(img: np.ndarray, box: np.ndarray, pad: float = 0.25) -> np.ndarray:
    """Axis-aligned crop around a text polygon (with padding)."""
    x0, y0 = box.min(axis=0); x1, y1 = box.max(axis=0)
    p = pad * min(x1 - x0, y1 - y0) + 4
    h, w = img.shape[:2]
    x0, y0 = int(max(0, x0 - p)), int(max(0, y0 - p))
    x1, y1 = int(min(w, x1 + p)), int(min(h, y1 + p))
    return img[y0:y1, x0:x1]


class Recorder:
    def __init__(self, out_dir: str, station: str = ""):
        self.out = Path(out_dir)
        (self.out / "images").mkdir(parents=True, exist_ok=True)
        (self.out / "crops").mkdir(parents=True, exist_ok=True)
        self.csv_path = self.out / "reads.csv"
        self.station = station or os.environ.get("COMPUTERNAME", "")
        self.seen = self._load_seen()

    def _load_seen(self) -> set[str]:
        if not self.csv_path.exists():
            return set()
        with open(self.csv_path, newline="", encoding="utf-8") as f:
            return {r["serial"] for r in csv.DictReader(f) if r.get("status") == "OK"}

    def is_repeat(self, serial: str) -> bool:
        return serial in self.seen

    def save(self, img: np.ndarray, out: PipelineOutput) -> dict:
        ts = datetime.now()
        stem = ts.strftime("%Y%m%d_%H%M%S_%f")[:-3]
        img_path = self.out / "images" / f"{stem}.jpg"
        ann_path = self.out / "images" / f"{stem}_annotated.jpg"
        cv2.imwrite(str(img_path), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        cv2.imwrite(str(ann_path), annotate(img, out), [cv2.IMWRITE_JPEG_QUALITY, 85])
        res = out.result
        crop_path = ""
        if res.best is not None:
            crop_path = str(self.out / "crops" / f"{stem}_{res.best.serial}.png")
            cv2.imwrite(crop_path, crop_box(img, res.best.box))
        row = {
            "timestamp": ts.isoformat(timespec="seconds"),
            "station": self.station,
            "status": res.status,
            "serial": res.best.serial if res.best else "",
            "date_code": res.best.extras.get("date_code", "") if res.best else "",
            "format": res.best.format_name if res.best else "",
            "score": f"{res.best.score:.3f}" if res.best else "",
            "corrections": res.best.corrections if res.best else "",
            "raw_text": res.best.raw if res.best else " | ".join(l.text for l in out.lines)[:500],
            "alternatives": ";".join(f"{c.serial}:{c.score:.2f}" for c in res.alternatives),
            "seconds": f"{out.seconds:.2f}",
            "image": str(img_path), "annotated": str(ann_path), "crop": crop_path,
        }
        new = not self.csv_path.exists()
        with open(self.csv_path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            if new:
                w.writeheader()
            w.writerow(row)
        if res.status == "OK":
            self.seen.add(res.best.serial)
        return row
