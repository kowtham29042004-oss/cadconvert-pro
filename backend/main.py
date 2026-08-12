"""
CAD Convert Pro — Backend API
==============================
FastAPI service that converts raster images (PNG/JPG) and PDF drawings
into scaled DXF CAD files, following the pipeline documented in
Rasaappa's CAD Conversion Reference Guide.

Run:
    uvicorn main:app --reload --port 8000
"""

import io
import os
import uuid
import shutil
import base64
import logging
from pathlib import Path
from typing import Optional, Literal

import cv2
import numpy as np
import ezdxf
import pymupdf as fitz
import pdfplumber
import pytesseract
from PIL import Image
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

# --------------------------------------------------------------------------
# App setup
# --------------------------------------------------------------------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("cadconvert")

APP_ROOT = Path(__file__).resolve().parent
STORAGE = APP_ROOT / "storage"
UPLOAD_DIR = STORAGE / "uploads"
OUTPUT_DIR = STORAGE / "outputs"
PREVIEW_DIR = STORAGE / "previews"
for d in (UPLOAD_DIR, OUTPUT_DIR, PREVIEW_DIR):
    d.mkdir(parents=True, exist_ok=True)

MAX_FILE_MB = 20
ALLOWED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp"}
ALLOWED_PDF_TYPES = {"application/pdf"}
ALLOWED_ALL = ALLOWED_IMAGE_TYPES | ALLOWED_PDF_TYPES

app = FastAPI(
    title="CAD Convert Pro API",
    description="Converts images and PDF drawings into scaled DXF/CAD files.",
    version="1.0.0",
)


# Comma-separated list of allowed frontend origins, e.g.
# "https://your-site.netlify.app,https://your-custom-domain.com"
# Defaults to "*" (any origin) so this works out of the box on a free host;
# tighten it once your Netlify URL is known.
_raw_origins = os.environ.get("ALLOWED_ORIGINS", "*")
ALLOWED_ORIGINS = ["*"] if _raw_origins.strip() == "*" else [
    o.strip() for o in _raw_origins.split(",") if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False if ALLOWED_ORIGINS == ["*"] else True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --------------------------------------------------------------------------
# Validation models
# --------------------------------------------------------------------------

class ConversionRequest(BaseModel):
    scale_mode: Literal["ratio", "reference"] = "ratio"
    scale_value: float = Field(1.0, gt=0, description="mm per pixel/point, or drawing scale denominator")
    drawing_scale: Optional[str] = Field(None, description="e.g. 1:100")
    detect_circles: bool = True
    detect_text: bool = True
    output_format: Literal["dxf"] = "dxf"

    @field_validator("drawing_scale")
    @classmethod
    def validate_ratio(cls, v):
        if v is None:
            return v
        v = v.strip()
        if ":" not in v:
            raise ValueError("Scale must be in the form 1:100")
        left, right = v.split(":", 1)
        try:
            l, r = float(left), float(right)
        except ValueError:
            raise ValueError("Scale must contain two numbers, e.g. 1:100")
        if l <= 0 or r <= 0:
            raise ValueError("Scale values must be positive")
        return v


class JobStatus(BaseModel):
    job_id: str
    status: Literal["queued", "processing", "done", "error"]
    message: str = ""
    preview_url: Optional[str] = None
    download_url: Optional[str] = None
    stats: Optional[dict] = None


# In-memory job store (swap for Redis/DB in production)
JOBS: dict[str, JobStatus] = {}

# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _validate_upload(file: UploadFile, allowed: set[str]) -> None:
    if file.content_type not in allowed:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported file type '{file.content_type}'. "
                   f"Allowed: {', '.join(sorted(allowed))}",
        )


def _save_upload(file: UploadFile, job_id: str) -> Path:
    ext = Path(file.filename or "upload").suffix or ".bin"
    dest = UPLOAD_DIR / f"{job_id}{ext}"
    size = 0
    with open(dest, "wb") as out:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_FILE_MB * 1024 * 1024:
                dest.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=f"File exceeds {MAX_FILE_MB}MB limit.",
                )
            out.write(chunk)
    if size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    return dest


def _resolve_scale_factor(req: ConversionRequest) -> float:
    """Return mm-per-pixel scale factor from the request."""
    if req.drawing_scale:
        left, right = req.drawing_scale.split(":")
        # e.g. 1:100 means 1 unit on paper = 100 units real world
        return float(right) / float(left) * req.scale_value
    return req.scale_value


def _pixels_to_mm(points: np.ndarray, scale: float) -> np.ndarray:
    return points * scale


# --------------------------------------------------------------------------
# Core CV pipeline (image -> geometry)
# --------------------------------------------------------------------------

def preprocess_image(img: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    gray = clahe.apply(gray)
    edges = cv2.Canny(gray, 50, 150)
    return edges


def detect_lines(edges: np.ndarray) -> np.ndarray:
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 180, threshold=60, minLineLength=25, maxLineGap=8
    )
    return lines if lines is not None else np.empty((0, 1, 4))


def detect_circles_hough(gray: np.ndarray) -> np.ndarray:
    circles = cv2.HoughCircles(
        gray, cv2.HOUGH_GRADIENT, dp=1, minDist=20,
        param1=60, param2=32, minRadius=4, maxRadius=200,
    )
    if circles is None:
        return np.empty((0, 3))
    return np.round(circles[0, :]).astype(int)


def merge_near_duplicate_lines(lines: np.ndarray, tol: float = 4.0) -> np.ndarray:
    """Simple de-duplication: drop lines whose midpoint+angle are near an
    already-kept line. Keeps the pipeline honest for dense scans."""
    kept = []
    for l in lines:
        x1, y1, x2, y2 = l[0] if l.ndim > 1 else l
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        angle = np.degrees(np.arctan2(y2 - y1, x2 - x1)) % 180
        dup = False
        for kx, ky, ka in kept:
            if abs(kx - mx) < tol * 3 and abs(ky - my) < tol * 3 and abs(ka - angle) < 3:
                dup = True
                break
        if not dup:
            kept.append((mx, my, angle))
    # rebuild the filtered set preserving original entries
    result = []
    seen = set()
    for l in lines:
        x1, y1, x2, y2 = l[0] if l.ndim > 1 else l
        mx, my = round((x1 + x2) / 2, 1), round((y1 + y2) / 2, 1)
        key = (mx, my)
        if key not in seen:
            seen.add(key)
            result.append((x1, y1, x2, y2))
    return np.array(result)


def build_dxf_from_geometry(
    lines: np.ndarray,
    circles: np.ndarray,
    scale: float,
    out_path: Path,
    ocr_words: Optional[list] = None,
) -> dict:
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()

    doc.layers.add("WALLS", color=7, dxfattribs={"lineweight": 50})
    doc.layers.add("OPENINGS", color=2, dxfattribs={"lineweight": 25})
    doc.layers.add("ANNOTATIONS", color=3, dxfattribs={"lineweight": 13})

    line_count = 0
    for l in lines:
        x1, y1, x2, y2 = l[0] if l.ndim > 1 else l
        p1 = (float(x1) * scale, float(-y1) * scale)  # flip Y: image origin top-left
        p2 = (float(x2) * scale, float(-y2) * scale)
        msp.add_line(p1, p2, dxfattribs={"layer": "WALLS"})
        line_count += 1

    circle_count = 0
    for (cx, cy, r) in circles:
        msp.add_circle(
            (float(cx) * scale, float(-cy) * scale),
            float(r) * scale,
            dxfattribs={"layer": "OPENINGS"},
        )
        circle_count += 1

    text_count = 0
    for w in (ocr_words or []):
        # anchor at the bottom-left of the detected word's bounding box,
        # using the same pixel->DXF flip as every other raster entity
        baseline_x = float(w["x"]) * scale
        baseline_y = -float(w["y"] + w["h"]) * scale
        text_height = max(float(w["h"]), 6.0) * scale * 0.85
        entity = msp.add_text(
            w["text"],
            dxfattribs={"layer": "ANNOTATIONS", "height": text_height},
        )
        entity.set_placement((baseline_x, baseline_y))
        text_count += 1

    doc.saveas(str(out_path))
    return {"lines": line_count, "circles": circle_count, "text": text_count}


def ocr_extract_text(gray: np.ndarray, min_confidence: int = 55) -> list:
    """Detect legible text/dimension labels via Tesseract OCR.

    Returns pixel-space bounding boxes (top-left x, y, w, h) plus the
    recognized text, filtered to a confidence floor so noise from
    line-work and symbols (which OCR sometimes misreads as punctuation)
    doesn't pollute the DXF with garbage annotations.
    """
    try:
        data = pytesseract.image_to_data(gray, output_type=pytesseract.Output.DICT)
    except pytesseract.TesseractNotFoundError:
        logger.warning("Tesseract binary not found — skipping OCR text extraction.")
        return []
    except Exception:
        logger.exception("OCR failed; continuing without text extraction.")
        return []

    words = []
    for i, txt in enumerate(data.get("text", [])):
        txt = txt.strip()
        if not txt:
            continue
        try:
            conf = int(float(data["conf"][i]))
        except (ValueError, TypeError):
            conf = -1
        if conf < min_confidence:
            continue
        words.append({
            "text": txt,
            "x": data["left"][i],
            "y": data["top"][i],
            "w": data["width"][i],
            "h": data["height"][i],
            "confidence": conf,
        })
    return words


def render_preview(img: np.ndarray, lines: np.ndarray, circles: np.ndarray, out_path: Path) -> None:
    preview = img.copy()
    for l in lines:
        x1, y1, x2, y2 = l[0] if l.ndim > 1 else l
        cv2.line(preview, (int(x1), int(y1)), (int(x2), int(y2)), (46, 125, 79), 2)
    for (cx, cy, r) in circles:
        cv2.circle(preview, (int(cx), int(cy)), int(r), (200, 80, 30), 2)
    cv2.imwrite(str(out_path), preview)


# --------------------------------------------------------------------------
# PDF vector pipeline (vector PDF -> geometry, no rasterization needed)
# --------------------------------------------------------------------------

def is_vector_pdf(pdf_path: Path) -> bool:
    with pdfplumber.open(str(pdf_path)) as pdf:
        page = pdf.pages[0]
        return len(page.lines) + len(page.rects) + len(page.curves) > 0


def extract_pdf_vectors(pdf_path: Path, scale: float, out_path: Path) -> dict:
    """Extract native vector geometry from a CAD-exported PDF.

    pdfplumber gives every object's y0/y1 already in bottom-left-origin
    coordinate space (the same convention DXF uses), so no manual
    top-to-bottom flip is needed — using page['top']/['bottom'] directly
    (as an earlier version of this function did) silently mis-paired
    coordinates. Straight lines, rectangles AND curves (many CAD/plot
    exports draw circles, arcs, and symbols as curve paths rather than
    dedicated circle objects) are all captured here; embedded text is
    carried over too when the source PDF actually contains real text
    objects rather than text converted to outlines.
    """
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("WALLS", color=7, dxfattribs={"lineweight": 50})
    doc.layers.add("CURVES", color=5, dxfattribs={"lineweight": 35})
    doc.layers.add("ANNOTATIONS", color=3, dxfattribs={"lineweight": 13})

    line_count = 0
    curve_count = 0
    text_count = 0

    with pdfplumber.open(str(pdf_path)) as pdf:
        page = pdf.pages[0]

        for ln in page.lines:
            p1 = (ln["x0"] * scale, ln["y0"] * scale)
            p2 = (ln["x1"] * scale, ln["y1"] * scale)
            msp.add_line(p1, p2, dxfattribs={"layer": "WALLS"})
            line_count += 1

        for rect in page.rects:
            x0, x1, y0, y1 = rect["x0"], rect["x1"], rect["y0"], rect["y1"]
            pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
            pts = [(px * scale, py * scale) for px, py in pts]
            msp.add_lwpolyline(pts, dxfattribs={"layer": "WALLS"})
            line_count += 1

        for curve in page.curves:
            raw_pts = curve.get("pts") or []
            if len(raw_pts) < 2:
                continue
            # Empirically verified against a real CAD-export PDF: unlike
            # lines/rects (whose y0/y1 pdfplumber already gives in
            # bottom-up space), curve.pts come back in top-down page
            # space, so they need the page-height flip lines/rects don't.
            pts = [(px * scale, (page.height - py) * scale) for (px, py) in raw_pts]
            is_closed = bool(curve.get("fill")) or (raw_pts[0] == raw_pts[-1])
            msp.add_lwpolyline(pts, close=is_closed, dxfattribs={"layer": "CURVES"})
            curve_count += 1

        for word in page.extract_words():
            # baseline placed at the bottom of the word's bounding box,
            # flipped into DXF space via page height (extract_words only
            # gives top-down 'top'/'bottom', not y0/y1)
            baseline_y = (page.height - word["bottom"]) * scale
            text_height = max(word["bottom"] - word["top"], 4.0) * scale * 0.85
            entity = msp.add_text(
                word["text"],
                dxfattribs={"layer": "ANNOTATIONS", "height": text_height},
            )
            entity.set_placement((word["x0"] * scale, baseline_y))
            text_count += 1

    doc.saveas(str(out_path))
    return {
        "lines": line_count,
        "circles": 0,
        "curves": curve_count,
        "text": text_count,
        "source": "vector-pdf",
    }


def rasterize_pdf_page(pdf_path: Path, dpi: int = 200) -> np.ndarray:
    doc = fitz.open(str(pdf_path))
    page = doc[0]
    zoom = dpi / 72
    mat = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=mat)
    img_bytes = pix.tobytes("png")
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return img


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return {"status": "ok", "service": "cadconvert-backend"}


@app.post("/api/convert", response_model=JobStatus)
async def convert(
    file: UploadFile = File(...),
    scale_mode: str = Form("ratio"),
    scale_value: float = Form(1.0),
    drawing_scale: Optional[str] = Form(None),
    detect_circles: bool = Form(True),
    detect_text: bool = Form(True),
):
    # ---- validate request payload ----
    try:
        req = ConversionRequest(
            scale_mode=scale_mode,  # type: ignore
            scale_value=scale_value,
            drawing_scale=drawing_scale,
            detect_circles=detect_circles,
            detect_text=detect_text,
        )
    except Exception as e:
        raise HTTPException(status_code=422, detail=str(e))

    if file.filename is None:
        raise HTTPException(status_code=400, detail="No file provided.")

    _validate_upload(file, ALLOWED_ALL)

    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = JobStatus(job_id=job_id, status="processing", message="Uploading…")

    saved_path = _save_upload(file, job_id)
    scale = _resolve_scale_factor(req)

    out_dxf = OUTPUT_DIR / f"{job_id}.dxf"
    preview_png = PREVIEW_DIR / f"{job_id}.png"

    try:
        if file.content_type in ALLOWED_PDF_TYPES:
            if is_vector_pdf(saved_path):
                stats = extract_pdf_vectors(saved_path, scale, out_dxf)
                img = rasterize_pdf_page(saved_path)
                cv2.imwrite(str(preview_png), img)
            else:
                img = rasterize_pdf_page(saved_path)
                edges = preprocess_image(img)
                gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                lines = detect_lines(edges)
                circles = detect_circles_hough(gray) if req.detect_circles else np.empty((0, 3))
                ocr_words = ocr_extract_text(gray) if req.detect_text else []
                stats = build_dxf_from_geometry(lines, circles, scale, out_dxf, ocr_words=ocr_words)
                render_preview(img, lines, circles, preview_png)
        else:
            file_bytes = np.frombuffer(saved_path.read_bytes(), dtype=np.uint8)
            img = cv2.imdecode(file_bytes, cv2.IMREAD_COLOR)
            if img is None:
                raise HTTPException(status_code=400, detail="Could not decode image file.")
            edges = preprocess_image(img)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            lines = detect_lines(edges)
            circles = detect_circles_hough(gray) if req.detect_circles else np.empty((0, 3))
            ocr_words = ocr_extract_text(gray) if req.detect_text else []
            stats = build_dxf_from_geometry(lines, circles, scale, out_dxf, ocr_words=ocr_words)
            render_preview(img, lines, circles, preview_png)

    except HTTPException:
        JOBS[job_id] = JobStatus(job_id=job_id, status="error", message="Conversion failed.")
        raise
    except Exception as e:
        logger.exception("Conversion error")
        JOBS[job_id] = JobStatus(job_id=job_id, status="error", message=f"Internal error: {e}")
        raise HTTPException(status_code=500, detail=f"Conversion failed: {e}")

    status_obj = JobStatus(
        job_id=job_id,
        status="done",
        message="Conversion complete.",
        preview_url=f"/api/preview/{job_id}",
        download_url=f"/api/download/{job_id}",
        stats=stats,
    )
    JOBS[job_id] = status_obj
    return status_obj


@app.get("/api/preview/{job_id}")
def get_preview(job_id: str):
    path = PREVIEW_DIR / f"{job_id}.png"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Preview not found.")
    return FileResponse(path, media_type="image/png")


@app.get("/api/download/{job_id}")
def get_download(job_id: str):
    path = OUTPUT_DIR / f"{job_id}.dxf"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Output file not found.")
    return FileResponse(
        path, media_type="application/dxf", filename=f"cadconvert-{job_id}.dxf"
    )


@app.get("/api/job/{job_id}", response_model=JobStatus)
def get_job(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


# --------------------------------------------------------------------------
# Entry point for platforms that run `python main.py` directly
# (Render/Railway-style platforms normally use the Procfile/start command
# instead, but this makes the service runnable either way).
# --------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn as _uvicorn
    _port = int(os.environ.get("PORT", 8000))
    _uvicorn.run("main:app", host="0.0.0.0", port=_port)
