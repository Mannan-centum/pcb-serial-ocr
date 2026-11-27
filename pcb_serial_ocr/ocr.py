"""PaddleOCR wrapper. The engine is slow to load, so it is created once and reused."""
from __future__ import annotations

import os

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
        )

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
