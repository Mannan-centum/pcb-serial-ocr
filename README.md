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

## How a read works
1. Crop to the board on the plain background.
2. Scan it with PaddleOCR (PP-OCRv5 mobile, CPU).
3. Close-ups: around anything that looks like the serial (a format match, a digit-heavy partial read, or the `EOS` / date-code line printed beside it), re-read an enlarged region 3–5 ways (plain, contrast-boosted, larger, upside down).
4. Match every read against the serial formats in `config.yaml`, correcting look-alike characters by position (O→0 in a digit slot, etc.).
5. Vote: **OK** needs ≥2 agreeing reads and no strong rival; otherwise **CHECK** (operator confirms); nothing → **NOT FOUND**.
6. If not confirmed: full-resolution scan, then a 90° scan.

## Serial formats (`config.yaml`)
```yaml
formats:
  - name: EOS silkscreen
    slots: 'N5 X3 A1 "-" N3-4'   # N digit, A letter, X either, "..." literal; 22601276D-902
    date_code_nearby: true       # also capture the YYWW beside it (EOS 2611)
```
A format can also be given in SigmaEms `WorkOrder.SerialNoFormat` syntax (`sigma: '%CEN%$YYWW$%MB%!NNNNN!'`), so phase 2 can take formats straight from Sigma.

## Results so far
46 photos of 4 boards (`Dataset/`, photos not committed): 41 confirmed correct, 3 flagged CHECK (value correct), 0 confirmed wrong, 2 not found (serial ~8 px tall). Average 4.9 s per photo on CPU. These numbers come from the same photos the pipeline was tuned on, so expect lower on new boards until tested at the station.
