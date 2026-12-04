"""Per-station settings saved from the GUI (not in config.yaml, so it stays untouched).

placement_box.json holds the serial box: the rectangle the operator places the board's serial
number under. Stored as fractions of the frame [x, y, w, h] so it still fits if the camera
resolution changes, plus whether reading is limited to it.
"""
from __future__ import annotations

import json
from pathlib import Path

BOX_FILE = Path(__file__).resolve().parent.parent / "placement_box.json"


def load_state() -> tuple[list[float] | None, bool]:
    """(box, enabled); box is None when none has been saved yet."""
    try:
        data = json.loads(BOX_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, True
    box = data.get("box")
    ok = isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)
    return ([float(v) for v in box] if ok else None), bool(data.get("enabled", True))


def load_box() -> list[float] | None:
    """The box the reader should use: None when unset or switched off."""
    box, enabled = load_state()
    return box if enabled else None


def save_state(box: list[float] | None, enabled: bool) -> None:
    data = {"box": [round(v, 5) for v in box] if box else None, "enabled": bool(enabled)}
    BOX_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def default_box(width: int, height: int, aspect: float = 1.6, height_frac: float = 0.3) -> list[float]:
    """A rectangle in the middle of the frame: height = height_frac of the frame height,
    width = aspect x height (wider than tall: the serial is one long line)."""
    bh = height_frac * height
    bw = min(aspect * bh, 0.95 * width)
    return [(width - bw) / 2 / width, (height - bh) / 2 / height, bw / width, bh / height]


def box_to_pixels(box, width: int, height: int) -> tuple[int, int, int, int]:
    fx, fy, fw, fh = box
    x, y = int(round(fx * width)), int(round(fy * height))
    w, h = int(round(fw * width)), int(round(fh * height))
    x, y = max(0, min(x, width - 1)), max(0, min(y, height - 1))
    return x, y, max(1, min(w, width - x)), max(1, min(h, height - y))
