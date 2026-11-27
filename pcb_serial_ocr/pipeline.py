"""One read = image in, decided serial out.

Stages (stops as soon as the vote is OK):
  1. scan    - OCR the board crop at moderate resolution to find where text is.
  2. zoom    - for every spot that looks like the serial (a format match, a digit-heavy
               partial read, or the "EOS"/date-code line printed next to it) cut a region
               around it from the full-resolution frame, enlarge it so the text is ~40 px
               tall, and re-read it several ways (plain, contrast-boosted, larger).
  3. fullres - if still not confirmed and the crop was downscaled, scan at full resolution
               (finds very small text) and zoom on what that finds.
  4. rotate  - last resort: scan the board turned 90 degrees.
Every read is a separate vote; see matcher.decide().
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

import cv2
import numpy as np

from .formats import SerialFormat
from .matcher import Candidate, OcrLine, ReadResult, decide, find_candidates
from .ocr import OcrEngine
from .preprocess import find_board_roi, rotate, unrotate_points

# "EOS" vendor mark, also as it reads when the line is upside down ("SOE") and the
# OCR's orientation check misses it
_EOS = re.compile(r"\b(?:E[O0]S\d?|S[O0]E)\b")
_DATE = re.compile(r"^\d{4}$")


@dataclass
class PipelineOutput:
    result: ReadResult
    lines: list[OcrLine]
    roi: tuple | None
    seconds: float
    passes: int
    stages: list[str]


class Reader:
    def __init__(self, engine: OcrEngine, formats: list[SerialFormat], cfg: dict):
        self.engine = engine
        self.formats = formats
        self.crop_to_board = bool(cfg.get("crop_to_board", True))
        self.rotation_fallback = bool(cfg.get("rotation_fallback", True))
        self.fixed_roi = cfg.get("roi")
        self.scan_side = int(cfg.get("scan_side", 2560))
        self.full_side = int(cfg.get("full_side", 4096))
        self.zoom_text_px = float(cfg.get("zoom_text_px", 40))
        self.max_zoom_regions = int(cfg.get("max_zoom_regions", 5))
        self.min_votes = int(cfg.get("min_votes", 2))

    # ------------------------------------------------------------------ main
    def read(self, img: np.ndarray) -> PipelineOutput:
        t0 = time.perf_counter()
        roi = tuple(self.fixed_roi) if self.fixed_roi else (find_board_roi(img) if self.crop_to_board else None)
        x, y, w, h = roi if roi else (0, 0, img.shape[1], img.shape[0])
        crop = img[y:y + h, x:x + w]

        self._lines: list[OcrLine] = []
        self._cands: list[Candidate] = []
        self._done_regions: list[tuple] = []
        self._passes = 0
        stages: list[str] = []

        def finished() -> ReadResult | None:
            r = decide(self._cands, self.formats, self.min_votes)
            return r if r.status == "OK" else None

        # 1 + 2: scan, then zoom on likely spots
        stages.append("scan")
        scan = self._scan(crop, (x, y), 0, self.scan_side, "scan")
        stages.append("zoom")
        self._zoom_all(img, scan)
        res = finished()

        # 3: full-resolution scan for tiny text
        if res is None and max(crop.shape[:2]) > self.scan_side:
            stages.append("fullres")
            full = self._scan(crop, (x, y), 0, self.full_side, "fullres")
            self._zoom_all(img, full)
            res = finished()

        # 4: rotated scan
        if res is None and self.rotation_fallback:
            stages.append("rotate")
            rot = self._scan(crop, (x, y), 1, self.scan_side, "rot90")
            self._zoom_all(img, rot)
            res = finished()

        if res is None:
            res = decide(self._cands, self.formats, self.min_votes)
        return PipelineOutput(res, self._lines, roi, time.perf_counter() - t0, self._passes, stages)

    # ------------------------------------------------------------------ stages
    def _scan(self, crop, offset, quarter_turns, side, source) -> list[OcrLine]:
        h, w = crop.shape[:2]
        self._passes += 1
        lines = self.engine.read(rotate(crop, quarter_turns), text_det_limit_side_len=side)
        for ln in lines:
            ln.box = unrotate_points(ln.box, quarter_turns, w, h) + np.array(offset, dtype=np.float32)
        self._lines.extend(lines)
        self._cands.extend(find_candidates(lines, self.formats, source))
        return lines

    def _zoom_all(self, img, lines: list[OcrLine], depth: int = 0):
        for rank, ln in self._anchors(lines)[: self.max_zoom_regions]:
            region = self._region_for(ln, rank, img.shape)
            if any(_overlap(region, r) > 0.6 for r in self._done_regions):
                continue
            self._done_regions.append(region)
            n0 = len(self._lines)
            tag = f"zoom{len(self._done_regions)}"
            self._zoom(img, region, ln)
            if self._region_confirmed(tag):
                return
            # a close-up often reveals a partial serial the scan missed: zoom once more on it
            if depth == 0:
                new = [l for l in self._lines[n0:] if self._rank(l) >= 2]
                if new:
                    self._zoom_all(img, new, depth + 1)

    def _zoom(self, img, region, anchor: OcrLine):
        rx, ry, rw, rh = region
        sub = img[ry:ry + rh, rx:rx + rw]
        if sub.size == 0:
            return
        text_h = max(anchor.height, 4.0)
        s = float(np.clip(self.zoom_text_px / text_h, 1.0, 4.0))
        vertical = _is_vertical(anchor.box)
        base = rotate(sub, 1) if vertical else sub
        gray = cv2.cvtColor(base, cv2.COLOR_BGR2GRAY)
        clahe = cv2.cvtColor(cv2.createCLAHE(clipLimit=3.0, tileGridSize=(4, 4)).apply(gray), cv2.COLOR_GRAY2BGR)
        # The text-line orientation check sometimes misses upside-down silkscreen, so each
        # region is also read turned 180 degrees; a wrong-way read simply finds no match.
        variants = [("plain", base, s, 0), ("clahe", clahe, s, 0), ("big", base, min(s * 1.4, 5.0), 0),
                    ("plain180", base, s, 2), ("clahe180", clahe, s, 2)]
        tag = f"zoom{len(self._done_regions)}"
        for name, src, scale, turn in variants:
            big = cv2.resize(src, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            bh, bw = big.shape[:2]
            self._passes += 1
            lines = self.engine.read(rotate(big, turn), text_det_limit_side_len=max(bh, bw) + 32,
                                     text_det_unclip_ratio=2.0)
            for ln in lines:
                pts = unrotate_points(ln.box, turn, bw, bh) / scale
                if vertical:
                    pts = unrotate_points(pts, 1, sub.shape[1], sub.shape[0])
                ln.box = pts + np.array([rx, ry], dtype=np.float32)
            self._lines.extend(lines)
            found = find_candidates(lines, self.formats, f"{tag}:{name}")
            self._cands.extend(found)
            if name == "big" and self._region_confirmed(tag):
                return  # the upright reads already agree; skip the upside-down ones

    # ------------------------------------------------------------------ helpers
    def _region_confirmed(self, tag: str) -> bool:
        mine = [c for c in self._cands if c.source.startswith(tag)]
        return decide(mine, self.formats, self.min_votes).status == "OK"

    def _rank(self, ln: OcrLine) -> int:
        """How likely a line is the serial or next to it: 3 match, 2 partial, 1 EOS/date, 0 no."""
        t = ln.text.upper()
        compact = re.sub(r"\s+", "", t)
        digits = sum(ch.isdigit() for ch in compact)
        if find_candidates([ln], self.formats):
            return 3
        if len(compact) >= 6 and digits >= 4 and digits / len(compact) >= 0.5:
            return 2  # digit-heavy partial read, e.g. '06E46S-274' or '22601276D'
        if _EOS.search(t) or _DATE.match(compact):
            return 1  # vendor/date line printed beside the serial
        return 0

    def _anchors(self, lines: list[OcrLine]) -> list[tuple[int, OcrLine]]:
        """(rank, line) for lines worth a close-up, best first."""
        scored = [(self._rank(ln), len(ln.text), ln) for ln in lines]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda r: (r[0], r[1]), reverse=True)
        return [(rank, ln) for rank, _, ln in scored]

    def _region_for(self, ln: OcrLine, rank: int, shape) -> tuple:
        """Box around a text line, widened along the line (catches truncated reads) and
        across it (catches the serial when the anchor is the EOS/date line above it).
        A short EOS/date anchor gets a much wider reach: the serial is ~13 characters long."""
        x0, y0 = ln.box.min(axis=0)
        x1, y1 = ln.box.max(axis=0)
        th = max(ln.height, 4.0)
        length = max(x1 - x0, y1 - y0)
        along = length * 0.35 + (10 if rank == 1 else 4) * th
        across = 3.0 * th
        if _is_vertical(ln.box):
            x0, x1, y0, y1 = x0 - across, x1 + across, y0 - along, y1 + along
        else:
            x0, x1, y0, y1 = x0 - along, x1 + along, y0 - across, y1 + across
        H, W = shape[:2]
        x0, y0 = int(max(0, x0)), int(max(0, y0))
        x1, y1 = int(min(W, x1)), int(min(H, y1))
        return x0, y0, x1 - x0, y1 - y0


def _is_vertical(box: np.ndarray) -> bool:
    w = box[:, 0].max() - box[:, 0].min()
    h = box[:, 1].max() - box[:, 1].min()
    return h > 1.3 * w


def _overlap(a, b) -> float:
    ax, ay, aw, ah = a; bx, by, bw, bh = b
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    return inter / max(1, min(aw * ah, bw * bh))
