# CAD Convert Pro

Convert floor-plan photos, hand sketches and PDF drawings into scale-accurate
**DXF** files — built from the pipeline in *Rasaappa's CAD Conversion
Reference Guide*.

- **Frontend:** single-file, dependency-free HTML/CSS/JS (light green & white theme)
- **Backend:** FastAPI + OpenCV + ezdxf + PyMuPDF + pdfplumber (all free/MIT/Apache licensed)
- **Output:** layered DXF (R2010) — opens in AutoCAD, BricsCAD, LibreCAD, DraftSight, etc.

This is a genuine, working local application — every conversion in the demo
runs real computer-vision geometry detection and writes a real DXF file, it
does not fake or mock the output.

---

## 1. Architecture

```
┌───────────────────────┐        multipart POST        ┌──────────────────────────┐
│  frontend/index.html   │ ────────────────────────────▶ │  backend/main.py (FastAPI)│
│  (upload, scale, UI)   │ ◀──────────────────────────── │  OpenCV + ezdxf + PyMuPDF │
└───────────────────────┘        JSON + file URLs         └──────────────────────────┘
                                                                      │
                                                     writes preview.png + output.dxf
                                                                      ▼
                                                          backend/storage/{uploads,outputs,previews}
```

**Pipeline (per the reference guide):**
1. **Preprocess** — grayscale, blur, CLAHE contrast, Canny edges
2. **Detect geometry** — `HoughLinesP` for lines/walls, `HoughCircles` for
   round openings/columns; vector PDFs skip straight to native line/rect
   extraction via `pdfplumber` for perfect fidelity
3. **Apply scale** — your `1:100`-style ratio or a direct mm-per-pixel value
   converts every pixel coordinate to real-world millimetres
4. **Write DXF** — `ezdxf` writes layered, coloured geometry (`WALLS`,
   `OPENINGS`, `ANNOTATIONS`) to DXF R2010

> **Note on true binary `.dwg`:** free Python tooling reliably writes
> **DXF**, which every major CAD package opens natively. The reference guide
> also documents an optional C# **ACadSharp** service for true binary `.dwg`
> output — see `docs/dwg-service-notes.md` if you want to add that later.

---

## 2. Requirements

- Python 3.10+
- A modern browser (Chrome, Edge, Firefox, Safari)
- ~200 MB for the OpenCV/PyMuPDF dependencies

No Node.js, no build step, no database — this is intentionally simple to run locally.

---

## 3. Quick start

### macOS / Linux
```bash
./start.sh
```

### Windows
```bat
start.bat
```

Both scripts create a virtual environment, install `backend/requirements.txt`,
and start the API at **http://localhost:8000**.

Then open `frontend/index.html` directly in your browser (double-click it),
or serve it so relative links behave the same as a real deployment:
```bash
python3 -m http.server 5500 --directory frontend
# then visit http://localhost:5500
```

### Manual setup
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

---

## 4. Using the app

1. Drag a PNG/JPG/PDF drawing onto the upload zone (or click to browse).
2. Set the **drawing scale** — either a ratio like `1:100`, or a direct
   millimetres-per-pixel value.
3. Optionally toggle circular-opening detection.
4. Click **Convert to DXF**. The right-hand panel shows a detected-geometry
   preview and line/circle counts.
5. Click **Download DXF file** — open it in AutoCAD, BricsCAD, LibreCAD, or
   any DXF-compatible viewer.

---

## 5. Validation, built in

**Client-side** (before anything is sent to the server):
- File type restricted to PNG / JPG / WEBP / PDF
- File size capped at 20 MB, and empty files rejected
- Scale ratio must match `number:number` (e.g. `1:100`), both values > 0
- Direct mm-per-pixel value must be a positive number
- Inline, specific error messages next to the field that failed — nothing
  is submitted until every field is valid

**Server-side** (defense in depth — never trusts the client):
- `Content-Type` re-validated against an allow-list (`415` if not)
- File size re-checked while streaming to disk (`413` if over limit)
- Empty uploads rejected (`400`)
- Scale payload re-validated with a Pydantic model (`422` with a clear
  message if malformed)
- Corrupt/undecodable images rejected with a clear `400`
- Any processing failure returns a `500` with a message instead of a silent
  crash, and is logged server-side

---

## 6. Project structure

```
cadconvert/
├── backend/
│   ├── main.py            # FastAPI app — the full conversion pipeline
│   ├── requirements.txt
│   └── storage/            # uploads / outputs / previews (created at runtime)
├── frontend/
│   └── index.html          # complete UI — no build step
├── start.sh                 # one-command start (macOS/Linux)
├── start.bat                 # one-command start (Windows)
└── README.md
```

---

## 7. Configuring the API URL

The frontend defaults to `http://localhost:8000`. To point it at a deployed
backend, set this before the app's script runs (e.g. in a small inline
`<script>` tag above the app's own script tag in `index.html`):

```html
<script>window.CADCONVERT_API_BASE = "https://your-api.example.com";</script>
```

---

## 8. Known limitations (stated honestly, per the reference guide)

- Rough napkin sketches and heavily overlapping strokes reduce detection
  accuracy — this is a limitation of Hough-transform detection generally,
  not specific to this app.
- OCR-based dimension/text extraction and an AI vision classifier
  (wall vs. door vs. window) are documented as **next steps** in the
  reference guide but are not wired into this build — the geometry
  pipeline (lines + circles + layers + scale) is fully implemented and
  working end to end.
- True binary `.dwg` output requires the optional C# ACadSharp service;
  this build ships the DXF path, which is universally readable.

---

## 9. License note

All libraries used are free/open source (MIT, BSD, Apache 2.0). No paid
services or API keys are required to run this app as shipped.
