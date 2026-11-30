"""PaddleOCR wrapper. The engine is slow to load, so it is created once and reused."""
from __future__ import annotations

import os

import cv2
import numpy as np

from .matcher import OcrLine

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")


class OcrEngine:
    def __init__(self, cfg: dict):
        from paddleocr import PaddleOCR  # imported lazily: heavy

        self.ocr = PaddleOCR(
            text_detection_model_name=cfg.get("det_model", "PP-OCRv5_mobile_det"),
            text_recognition_model_name=cfg.get("rec_model", "PP-OCRv5_mobile_rec"),
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=bool(cfg.get("textline_orientation", True)),
            text_det_limit_type="max",
            text_det_limit_side_len=2560,
            text_det_box_thresh=float(cfg.get("det_box_thresh", 0.5)),
            text_det_unclip_ratio=float(cfg.get("det_unclip_ratio", 1.6)),
            text_rec_score_thresh=float(cfg.get("rec_score_thresh", 0.3)),
            device=cfg.get("device", "cpu"),
            # oneDNN = ~10x faster on CPU. Needs paddlepaddle 3.2.x: 3.3.x crashes with it on Windows
            # (ConvertPirAttribute2RuntimeAttribute). Set enable_mkldnn: false if you must run 3.3.
            enable_mkldnn=bool(cfg.get("enable_mkldnn", True)),
            cpu_threads=int(cfg.get("cpu_threads", os.cpu_count() or 8)),
        )
        self.rec_score_thresh = float(cfg.get("rec_score_thresh", 0.3))
        self._cfg = cfg
        self._det = self._rec = None

    def _quick_models(self):
        """Stand-alone detector + recogniser for read_quick (same model files, loaded once)."""
        if self._det is None:
            from paddleocr import TextDetection, TextRecognition
            common = dict(device=self._cfg.get("device", "cpu"), enable_mkldnn=bool(self._cfg.get("enable_mkldnn", True)),
                          cpu_threads=int(self._cfg.get("cpu_threads", os.cpu_count() or 8)))
            self._det = TextDetection(model_name=self._cfg.get("det_model", "PP-OCRv5_mobile_det"),
                                      limit_type="max", box_thresh=float(self._cfg.get("det_box_thresh", 0.5)),
                                      unclip_ratio=float(self._cfg.get("det_unclip_ratio", 1.6)), **common)
            self._rec = TextRecognition(model_name=self._cfg.get("rec_model", "PP-OCRv5_mobile_rec"), **common)
        return self._det, self._rec

    def read_quick(self, img: np.ndarray, side: int, min_aspect: float = 2.5, max_lines: int = 40) -> list[OcrLine]:
        """Detect all text but recognise only long, thin lines (serial-shaped).

        Reading every component label is what makes a full scan slow on dense boards
        (150+ lines); the serial is a 13-14 character line, so it is always among the long ones.
        """
        det, rec = self._quick_models()
        polys = det.predict(img, limit_side_len=side)[0]["dt_polys"]
        picked = []
        for p in polys:
            box = np.asarray(p, dtype=np.float32).reshape(-1, 2)[:4]
            x0, y0 = np.floor(box.min(axis=0)).astype(int)
            x1, y1 = np.ceil(box.max(axis=0)).astype(int)
            w, h = x1 - x0, y1 - y0
            if min(w, h) < 4 or max(w, h) / max(min(w, h), 1) < min_aspect:
                continue
            crop = img[max(0, y0):y1 + 1, max(0, x0):x1 + 1]
            if h > w:  # vertical text: make it horizontal (which way up is settled below)
                crop = cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE)
            picked.append((max(w, h) / max(min(w, h), 1), box, crop))
        picked.sort(key=lambda t: t[0], reverse=True)
        picked = picked[:max_lines]
        if not picked:
            return []
        # no orientation model here, so read every line both ways up and keep the
        # more confident read (a board placed upside down otherwise reads as garbage)
        crops = [c for _, _, c in picked] + [cv2.rotate(c, cv2.ROTATE_180) for _, _, c in picked]
        reads = [(r["rec_text"], float(r["rec_score"])) for r in rec.predict(crops, batch_size=16)]
        n = len(picked)
        lines = []
        for i, (_, box, _) in enumerate(picked):
            t, sc = max(reads[i], reads[i + n], key=lambda ts: ts[1])
            if t.strip() and sc >= self.rec_score_thresh:
                lines.append(OcrLine(t, sc, box.copy()))
        return lines

    def read(self, img: np.ndarray, **overrides) -> list[OcrLine]:
        """OCR a BGR image; boxes are in that image's pixel coordinates.

        `overrides` are per-call PaddleOCR predict options, e.g. text_det_limit_side_len.
        """
        res = self.ocr.predict(img, **overrides)
        lines: list[OcrLine] = []
        for r in res:
            for t, s, p in zip(r["rec_texts"], r["rec_scores"], r["rec_polys"]):
                if not t.strip():
                    continue
                box = np.asarray(p, dtype=np.float32).reshape(-1, 2)[:4].copy()
                lines.append(OcrLine(t, float(s), box))
        return lines
