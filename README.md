# pcb-serial-ocr
Reads silkscreen serial numbers on PCBs using a 4K camera and records them for traceability. It finds the number by its format, so new board types work with little or no setup.

Phase 1 (this code): OCR only. Phase 2: connect to SigmaEms.

## Setup (Windows, Python 3.12)
```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```
- **paddlepaddle must be 3.2.2.** 3.3.x crashes on Windows with oneDNN, and running without oneDNN is ~10x slower.
- Install only `opencv-contrib-python` (PaddleOCR's pin). Adding `opencv-python` as well breaks `cv2`.
- OCR models (~28 MB) download to `%USERPROFILE%\.paddlex\official_models` on first run. On the office network Hugging Face is blocked by SSL inspection; PaddleOCR falls back to Baidu's server, which works but is slow.

## Use
| Command | What it does |
|---|---|
| `run_gui.bat` / `python -m pcb_serial_ocr gui` | Test window: camera preview, **Take Photo** (or SPACE) → serial shown on screen. **Open Image…** tests saved photos. |
| `python -m pcb_serial_ocr live` | Plain OpenCV station window; every read is logged to `output/reads.csv` with images and serial crops |
| `python -m pcb_serial_ocr image <file or folder> [-v] [--out dir]` | Read saved photos (`-v` prints all OCR text) |
| `python -m pcb_serial_ocr eval [Dataset/labels.csv] [--out dir]` | Accuracy against labelled photos (`labels.csv`: folder,serial,date_code) |
| `python -m pcb_serial_ocr cameras` | List camera indexes |

Close the Windows Camera app first; it holds the camera exclusively.

### Serial box
The GUI shows a green box, wider than it is tall ("Place serial number inside"); everything outside it is dimmed. The operator places the board so its serial number sits inside the box, and **only text centred inside the box is read**. A close-up may reach past the edge, so a serial sitting near the edge is never cut off.
- **Set Box**: drag a box over where the serial will be (it keeps the `ui.box_aspect` shape, 1.6 wide : 1 tall). Keep it snug, about 2x the serial's length. A loose box lets in more neighbouring text, which is slower and less reliable.
- **Reset Box**: back to the default box in the middle of the view.
- **Read only inside box**: untick to read the whole board instead. This also applies to **Open Image...**, so untick it to test photos taken elsewhere.
- Saved per station in `placement_box.json` (not committed). Set it again if the camera is moved.

## How a read works
1. With a serial box: read only inside it. Otherwise crop to the board on the plain background.
2. Quick scan: find all text, but read only the long, serial-shaped lines (both ways up). Dense boards have 150+ component labels, and reading them all was most of the time.
3. If that didn't confirm the serial: a full PaddleOCR scan (PP-OCRv5 mobile, CPU).
4. Close-ups: around anything that looks like the serial (a format match, a digit-heavy partial read, or the `EOS` / date-code line printed beside it), re-read an enlarged region 3–5 ways (plain, contrast-boosted, larger, upside down).
5. Match every read against the serial formats in `config.yaml`, correcting look-alike characters by position (O→0 in a digit slot, etc.).
6. Vote: **OK** needs ≥2 agreeing reads and no strong rival; otherwise **CHECK** (operator confirms); nothing → **NOT FOUND**.
7. If not confirmed: full-resolution scan, then a 90° scan. `time_budget_s` can cut these slow fallbacks short (off by default: accuracy first).

## Serial formats (`config.yaml`)
```yaml
formats:
  - name: EOS silkscreen
    slots: 'N5 X3 A1 "-" N3-4'   # N digit, A letter, X either, "..." literal; 22601276D-902
    date_code_nearby: true       # also capture the YYWW beside it (EOS 2611)
```
A format can also be given in SigmaEms `WorkOrder.SerialNoFormat` syntax (`sigma: '%CEN%$YYWW$%MB%!NNNNN!'`), so phase 2 can take formats straight from Sigma.

## Results so far
46 photos of 4 boards (`Dataset/`, photos not committed). Tuned on these same photos, so expect lower on new boards until tested at the station.

| Mode | Confirmed correct | CHECK (right / wrong value) | Confirmed wrong | Not found | Avg / max time |
|---|---|---|---|---|---|
| Whole board | 42 | 2 / 0 | 0 | 2 (serial ~8 px tall) | 3.1 s / 6.4 s |
| Serial box, snug (2.2x serial length)* | 42 of 44 | 0 / 2 | 0 | 0 | 1.9 s / 3.9 s |
| Serial box, loose (3.5x)* | 39 of 44 | 3 / 2 | 0 | 0 | 2.4 s / 10.4 s |

\* Simulated: a square placed off-centre over the serial in each photo where its position was known.
