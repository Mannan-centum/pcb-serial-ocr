"""Live station app: preview window, SPACE to read, Q to quit."""
from __future__ import annotations

import threading
import time

import cv2
import numpy as np

from .camera import Camera
from .pipeline import PipelineOutput, Reader
from .recorder import COLORS, Recorder, annotate
from .station import box_to_pixels

WINDOW = "PCB Serial OCR  [SPACE] read   [Q] quit"


def run_live(reader: Reader, recorder: Recorder, cam_cfg: dict, preview_width: int = 1600):
    cam = Camera(cam_cfg)
    print(cam.settings())
    if cam.width < 3840:
        print(f"WARNING: camera gave {cam.width}x{cam.height}, not 4K — small serials may not read.")
    cv2.namedWindow(WINDOW, cv2.WINDOW_NORMAL)

    state = {"busy": False, "last": None, "last_img": None, "msg": "Place board and press SPACE", "until": 0.0}

    def worker(frame: np.ndarray):
        try:
            out: PipelineOutput = reader.read(frame)
            res = out.result
            repeat = res.status == "OK" and recorder.is_repeat(res.best.serial)
            row = recorder.save(frame, out)
            msg = f"{res.status}: {row['serial'] or '-'}"
            if row["date_code"]:
                msg += f"  date {row['date_code']}"
            if repeat:
                msg += "  [ALREADY RECORDED]"
            msg += f"   ({out.seconds:.1f}s)"
            print(msg, "| alternatives:", row["alternatives"] or "none")
            state.update(last=out, last_img=annotate(frame, out), msg=msg, until=time.time() + 6)
        except Exception as e:  # keep the station running
            state.update(msg=f"ERROR: {e}", last=None, until=time.time() + 6)
            print("ERROR:", e)
        finally:
            state["busy"] = False

    try:
        while True:
            frame = cam.read()
            if frame is None:
                continue
            showing_result = state["last_img"] is not None and time.time() < state["until"]
            view = state["last_img"] if showing_result else frame
            scale = preview_width / view.shape[1]
            disp = cv2.resize(view, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            if not showing_result:
                if reader.placement_box:
                    bx, by, bw, bh = (int(v * scale) for v in box_to_pixels(reader.placement_box, *frame.shape[1::-1]))
                    cv2.rectangle(disp, (bx, by), (bx + bw, by + bh), (0, 220, 0), 2)
                    cv2.putText(disp, "Place serial number inside", (bx, max(62, by - 8)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 220, 0), 2, cv2.LINE_AA)
                color = (90, 90, 90)
                text = "Reading..." if state["busy"] else state["msg"]
                if state["last"] is not None and not state["busy"]:
                    color = COLORS[state["last"].result.status]
                cv2.rectangle(disp, (0, 0), (disp.shape[1], 44), color, -1)
                cv2.putText(disp, text, (12, 31), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
            cv2.imshow(WINDOW, disp)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), ord("Q"), 27):
                break
            if key == ord(" ") and not state["busy"]:
                state.update(busy=True, last_img=None, until=0.0)
                threading.Thread(target=worker, args=(frame.copy(),), daemon=True).start()
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
    finally:
        cam.release()
        cv2.destroyAllWindows()
