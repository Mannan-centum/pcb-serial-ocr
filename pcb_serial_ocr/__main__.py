"""CLI:
  python -m pcb_serial_ocr gui                  test window: camera preview, Take Photo, show text
  python -m pcb_serial_ocr live                 station app (camera)
  python -m pcb_serial_ocr image <file|folder>  read saved images
  python -m pcb_serial_ocr eval [labels.csv]    accuracy against labelled photos
  python -m pcb_serial_ocr cameras              list camera indexes
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff"}


def load_config(path: str | None) -> dict:
    p = Path(path) if path else ROOT / "config.yaml"
    with open(p, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    from .station import load_box
    pipe = cfg.setdefault("pipeline", {}) or {}
    cfg["pipeline"] = pipe
    if pipe.get("placement_box") is None:
        pipe["placement_box"] = load_box()   # drawn in the GUI with "Set Box"
    return cfg


def build_reader(cfg: dict):
    from .formats import load_formats
    from .ocr import OcrEngine
    from .pipeline import Reader

    formats = load_formats(cfg["formats"])
    print("Loading OCR models...", flush=True)
    return Reader(OcrEngine(cfg.get("ocr", {})), formats, cfg.get("pipeline", {}))


def _images(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    return sorted(p for p in target.rglob("*") if p.suffix.lower() in IMG_EXT)


def _imread(p: Path):
    import cv2
    import numpy as np
    # np.fromfile handles non-ASCII / spaced Windows paths that cv2.imread can choke on
    return cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)


def cmd_image(args, cfg):
    import cv2
    from .recorder import annotate

    reader = build_reader(cfg)
    out_dir = Path(args.out) if args.out else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    for p in _images(Path(args.target)):
        img = _imread(p)
        out = reader.read(img)
        r = out.result
        dc = r.best.extras.get("date_code", "") if r.best else ""
        print(f"{p.name:40s} {r.status:10s} {r.best.serial if r.best else '-':18s} "
              f"date={dc or '-':5s} score={r.best.score if r.best else 0:.2f} {out.seconds:5.1f}s")
        if args.verbose:
            for ln in out.lines:
                print(f"    {ln.score:.2f}  {ln.text}")
        if out_dir:
            cv2.imencode(".jpg", annotate(img, out))[1].tofile(str(out_dir / f"{p.stem}_annotated.jpg"))


def cmd_eval(args, cfg):
    import cv2
    from .recorder import annotate

    labels_path = Path(args.labels) if args.labels else ROOT / "Dataset" / "labels.csv"
    base = labels_path.parent
    with open(labels_path, newline="", encoding="utf-8") as f:
        labels = list(csv.DictReader(f))
    reader = build_reader(cfg)
    out_dir = Path(args.out) if args.out else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    # PASS  = OK and correct              CHECK = flagged AMBIGUOUS, shown value correct
    # CHECKX = flagged, shown value wrong  WRONG = OK but wrong (the dangerous case)   MISS = nothing
    counts = {k: 0 for k in ("PASS", "CHECK", "CHECKX", "WRONG", "MISS")}
    date_ok = date_total = 0
    times = []
    for lab in labels:
        for p in _images(base / lab["folder"]):
            img = _imread(p)
            out = reader.read(img)
            r = out.result
            times.append(out.seconds)
            got = r.best.serial if r.best else ""
            if r.status == "NOT_FOUND":
                verdict = "MISS"
            elif r.status == "OK":
                verdict = "PASS" if got == lab["serial"] else "WRONG"
            else:
                verdict = "CHECK" if got == lab["serial"] else "CHECKX"
            counts[verdict] += 1
            if lab.get("date_code") and verdict == "PASS":
                date_total += 1
                date_ok += r.best.extras.get("date_code") == lab["date_code"]
            votes = f"v{r.best.votes}" if r.best else "  "
            print(f"{verdict:6s} {lab['folder']}/{p.name:34s} {r.status:9s} got={got or '-':16s} {votes:3s} "
                  f"want={lab['serial']:16s} {out.seconds:5.1f}s {'+'.join(out.stages)}"
                  + (f"  alts={[c.serial for c in r.alternatives[:3]]}" if verdict != "PASS" else ""), flush=True)
            if out_dir:
                cv2.imencode(".jpg", annotate(img, out))[1].tofile(
                    str(out_dir / f"{verdict}_{lab['folder'].replace(' ', '_')}_{p.stem}.jpg"))
    total = sum(counts.values())
    pct = lambda n: f"{100 * n / max(total, 1):.0f}%"
    print(f"\n{total} photos:")
    print(f"  confirmed correct (PASS)          {counts['PASS']:3d}  {pct(counts['PASS'])}")
    print(f"  flagged for check, value right    {counts['CHECK']:3d}  {pct(counts['CHECK'])}")
    print(f"  flagged for check, value wrong    {counts['CHECKX']:3d}  {pct(counts['CHECKX'])}")
    print(f"  confirmed but WRONG (dangerous)   {counts['WRONG']:3d}  {pct(counts['WRONG'])}")
    print(f"  not found                         {counts['MISS']:3d}  {pct(counts['MISS'])}")
    if date_total:
        print(f"date code: {date_ok}/{date_total} correct on confirmed reads")
    if times:
        print(f"time per image: avg {sum(times) / len(times):.1f}s, max {max(times):.1f}s")


def cmd_live(args, cfg):
    from .app import run_live
    from .recorder import Recorder

    reader = build_reader(cfg)
    rec = Recorder(cfg.get("output", {}).get("dir", str(ROOT / "output")), cfg.get("output", {}).get("station", ""))
    run_live(reader, rec, cfg.get("camera", {}), int(cfg.get("ui", {}).get("preview_width", 1600)))


def cmd_gui(args, cfg):
    from .gui import run_gui
    run_gui(cfg, lambda: build_reader(cfg))


def cmd_cameras(args, cfg):
    from .camera import list_cameras
    cams = list_cameras()
    if not cams:
        print("No cameras found")
    for i, w, h in cams:
        print(f"index {i}: default frame {w}x{h}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="pcb_serial_ocr")
    ap.add_argument("--config", help="config.yaml path (default: repo root)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("image"); s.add_argument("target"); s.add_argument("--out"); s.add_argument("-v", "--verbose", action="store_true")
    s = sub.add_parser("eval"); s.add_argument("labels", nargs="?"); s.add_argument("--out")
    sub.add_parser("live")
    sub.add_parser("gui")
    sub.add_parser("cameras")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    {"image": cmd_image, "eval": cmd_eval, "live": cmd_live, "gui": cmd_gui,
     "cameras": cmd_cameras}[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
