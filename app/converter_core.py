#!/usr/bin/env python3
"""
converter_core.py - the conversion engine behind File Converter.

Everything in this file works without the GUI, so it can also be used from
Terminal, for example:

    python3 converter_core.py --to pdf photo.heic notes.docx
    python3 converter_core.py --to pdf --combine scan1.jpg scan2.jpg
    python3 converter_core.py --list report.pdf
    python3 converter_core.py --tools
"""
from __future__ import annotations

import base64
import csv
import html as html_lib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import warnings
from dataclasses import dataclass, field
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Optional

VERSION = "1.0.0"
APP_NAME = "File Converter"

# --------------------------------------------------------------------------
# Environment: apps launched from Finder get a tiny PATH, so add the usual
# Homebrew / MacPorts locations where ffmpeg and friends live.
# --------------------------------------------------------------------------
_EXTRA_BIN = ["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"]


def _augment_path() -> None:
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    for p in _EXTRA_BIN:
        if p not in parts and os.path.isdir(p):
            parts.append(p)
    for p in ("/usr/bin", "/bin", "/usr/sbin", "/sbin"):
        if p not in parts:
            parts.append(p)
    os.environ["PATH"] = os.pathsep.join(parts)


_augment_path()
logging.getLogger("pdf2docx").setLevel(logging.ERROR)
warnings.filterwarnings("ignore", message=r".*fitz.*deprecated", category=FutureWarning)


# --------------------------------------------------------------------------
# Errors, options, cancellation
# --------------------------------------------------------------------------
class ConversionError(Exception):
    """A conversion failed; the message is shown to the user."""


class MissingTool(ConversionError):
    """An optional helper program (ffmpeg, LibreOffice) is not installed."""


class Cancelled(ConversionError):
    def __init__(self) -> None:
        super().__init__("Cancelled")


@dataclass
class Options:
    quality: int = 90            # 1-100, for JPG / WebP / HEIC / AVIF and images inside PDFs
    page_size: str = "letter"    # letter | a4 | fit   (images -> PDF)
    dpi: int = 150               # PDF / document pages -> images
    combine_pdf: bool = False    # merge everything into one PDF when the target is PDF


class CancelToken:
    """Shared flag that lets the GUI stop a running batch (and kill ffmpeg etc.)."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            for p in list(self._procs):
                try:
                    p.kill()
                except Exception:
                    pass

    def check(self) -> None:
        if self._event.is_set():
            raise Cancelled()

    def register(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.add(proc)
        if self._event.is_set():
            proc.kill()

    def unregister(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.discard(proc)


Progress = Optional[Callable[[int], None]]


# --------------------------------------------------------------------------
# Formats
# --------------------------------------------------------------------------
ALIASES = {
    "jpeg": "jpg", "jpe": "jpg", "jfif": "jpg", "tif": "tiff", "heif": "heic",
    "htm": "html", "xhtml": "html", "markdown": "md", "aif": "aiff", "oga": "ogg",
    "text": "txt",
}

IMAGE_EXTS = {"jpg", "png", "heic", "webp", "gif", "bmp", "tiff", "ico", "avif",
              "psd", "tga", "ppm", "pgm", "pbm", "dib", "icns", "jp2"}
VECTOR_EXTS = {"svg"}
PDF_EXTS = {"pdf"}
WORD_EXTS = {"docx", "doc", "odt", "rtf", "pages"}
TEXT_EXTS = {"txt", "md", "html"}
SHEET_EXTS = {"xlsx", "xlsm", "xls", "ods", "numbers", "csv", "tsv", "json"}
SLIDE_EXTS = {"pptx", "ppt", "odp", "key"}
EBOOK_EXTS = {"epub", "mobi", "fb2", "xps", "cbz"}
AUDIO_EXTS = {"mp3", "wav", "m4a", "aac", "flac", "ogg", "opus", "aiff", "wma", "amr", "caf"}
VIDEO_EXTS = {"mp4", "mov", "m4v", "mkv", "avi", "webm", "wmv", "flv", "mpg", "mpeg",
              "3gp", "mts", "m2ts"}

KINDS = [
    ("image", IMAGE_EXTS), ("vector", VECTOR_EXTS), ("pdf", PDF_EXTS), ("word", WORD_EXTS),
    ("text", TEXT_EXTS), ("sheet", SHEET_EXTS), ("slides", SLIDE_EXTS), ("ebook", EBOOK_EXTS),
    ("audio", AUDIO_EXTS), ("video", VIDEO_EXTS),
]

DESCRIPTIONS = {
    "pdf": "PDF document", "jpg": "JPG image", "png": "PNG image", "heic": "HEIC image (iPhone)",
    "webp": "WebP image", "gif": "GIF image", "tiff": "TIFF image", "bmp": "BMP image",
    "ico": "ICO icon", "avif": "AVIF image",
    "docx": "Word document", "odt": "OpenDocument text", "rtf": "Rich Text", "txt": "Plain text",
    "html": "Web page", "xlsx": "Excel spreadsheet", "csv": "CSV (comma-separated)",
    "tsv": "TSV (tab-separated)", "json": "JSON data", "ods": "OpenDocument spreadsheet",
    "pptx": "PowerPoint presentation",
    "mp4": "MP4 video", "mov": "QuickTime video", "mkv": "MKV video", "webm": "WebM video",
    "avi": "AVI video", "mp3": "MP3 audio", "m4a": "M4A audio (AAC)", "wav": "WAV audio",
    "flac": "FLAC audio (lossless)", "aac": "AAC audio", "ogg": "OGG Vorbis audio",
    "opus": "Opus audio", "aiff": "AIFF audio",
}

# Display order for the "Convert to" menu
TARGET_ORDER = ["pdf", "jpg", "png", "heic", "webp", "gif", "tiff", "bmp", "ico", "avif",
                "docx", "odt", "rtf", "txt", "html", "pptx", "xlsx", "csv", "tsv", "json", "ods",
                "mp4", "mov", "mkv", "webm", "avi", "mp3", "m4a", "wav", "flac", "aac", "ogg",
                "opus", "aiff"]

IMAGE_TARGETS = ["pdf", "jpg", "png", "heic", "webp", "gif", "tiff", "bmp", "ico", "avif"]
LOSSY_IMAGE_TARGETS = {"jpg", "webp", "heic", "avif"}
AUDIO_TARGETS = ["mp3", "m4a", "wav", "flac", "aac", "ogg", "opus", "aiff"]
VIDEO_TARGETS = ["mp4", "mov", "mkv", "webm", "avi", "gif", "mp3", "m4a", "wav"]


def norm_ext(path_or_ext) -> str:
    s = str(path_or_ext)
    e = (Path(s).suffix if ("." in s and not s.startswith(".")) or "/" in s else s)
    e = e.lower().lstrip(".")
    return ALIASES.get(e, e)


def kind_of(path) -> str | None:
    ext = norm_ext(Path(path).suffix)
    for kind, exts in KINDS:
        if ext in exts:
            return kind
    return None


def targets_for(path) -> list[str]:
    """Formats a given file can be converted to."""
    ext = norm_ext(Path(path).suffix)
    kind = kind_of(path)
    if kind == "image":
        t = list(IMAGE_TARGETS)
    elif kind == "vector":
        t = ["png", "jpg", "pdf", "webp"]
    elif kind == "pdf":
        t = ["docx", "jpg", "png", "webp", "tiff", "heic", "txt", "pdf"]
    elif kind == "word":
        t = ["pdf", "docx", "txt", "html", "odt", "rtf", "jpg", "png"]
    elif kind == "text":
        t = {"txt": ["pdf", "docx", "html"],
             "md": ["pdf", "docx", "html"],
             "html": ["pdf", "docx", "txt"]}[ext]
    elif kind == "sheet":
        t = {"csv": ["xlsx", "json", "tsv", "pdf", "html"],
             "tsv": ["csv", "xlsx", "json", "pdf", "html"],
             "json": ["csv", "xlsx", "tsv"],
             "xlsx": ["csv", "pdf", "json", "tsv", "html", "ods"],
             "xlsm": ["xlsx", "csv", "pdf", "json", "tsv", "html"]}.get(
            ext, ["xlsx", "csv", "pdf", "json", "tsv", "html"])
    elif kind == "slides":
        t = ["pdf", "png", "jpg", "pptx"]
    elif kind == "ebook":
        t = ["pdf", "txt"]
    elif kind == "audio":
        t = list(AUDIO_TARGETS)
    elif kind == "video":
        t = list(VIDEO_TARGETS)
    else:
        return []
    if ext != "pdf":
        t = [x for x in t if x != ext]
    return t


def describe(target: str) -> str:
    return DESCRIPTIONS.get(target, target.upper())


# --------------------------------------------------------------------------
# Helper programs
# --------------------------------------------------------------------------
@lru_cache(maxsize=None)
def find_ffmpeg() -> str | None:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # bundled fallback binary
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return None


@lru_cache(maxsize=None)
def find_soffice() -> str | None:
    candidates = [
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        os.path.expanduser("~/Applications/LibreOffice.app/Contents/MacOS/soffice"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return shutil.which("soffice") or shutil.which("libreoffice")


@lru_cache(maxsize=None)
def find_textutil() -> str | None:
    return shutil.which("textutil") if sys.platform == "darwin" else None


@lru_cache(maxsize=None)
def find_sips() -> str | None:
    return shutil.which("sips") if sys.platform == "darwin" else None


def _has_module(name: str) -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def tool_status() -> dict[str, str | None]:
    """What's installed - shown in the app's status bar / Help menu."""
    return {
        "ffmpeg (audio & video)": find_ffmpeg(),
        "LibreOffice (Office files)": find_soffice(),
        "HEIC support": "pillow-heif" if _has_module("pillow_heif") else (find_sips() and "macOS sips"),
        "PDF engine": "PyMuPDF" if (_has_module("pymupdf") or _has_module("fitz")) else None,
        "PDF -> Word": "pdf2docx" if _has_module("pdf2docx") else None,
    }


def requirement(path, target: str) -> str | None:
    """Return the name of a helper program this conversion needs but that is
    missing (or None if it can run right now)."""
    ext = norm_ext(Path(path).suffix)
    kind = kind_of(path)
    if kind in ("audio", "video"):
        return None if find_ffmpeg() else "ffmpeg"
    lo = find_soffice()
    if kind == "slides" or ext in ("pages", "numbers", "xls", "ods"):
        return None if lo else "LibreOffice"
    if kind == "sheet" and target == "ods":
        return None if lo else "LibreOffice"
    if kind == "word":
        if lo:
            return None
        if ext in ("doc", "odt", "rtf") and not find_textutil():
            return "LibreOffice"
        if ext == "docx" and target in ("odt", "rtf") and not find_textutil():
            return "LibreOffice"
    if kind == "pdf" and target == "docx" and not _has_module("pdf2docx"):
        return "pdf2docx"
    return None


def _run(cmd: list[str], cancel: CancelToken | None = None, timeout: float | None = None,
         on_stdout: Callable[[str], None] | None = None,
         on_stderr: Callable[[str], None] | None = None) -> tuple[int, str, str]:
    """Run a program, streaming its output, and kill it if the user cancels."""
    if cancel:
        cancel.check()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, text=True, errors="replace")
    if cancel:
        cancel.register(proc)
    out_lines: list[str] = []
    err_lines: list[str] = []

    def pump(stream, sink, cb):
        for line in stream:
            sink.append(line)
            if len(sink) > 400:
                del sink[:200]
            if cb:
                try:
                    cb(line.rstrip("\n"))
                except Exception:
                    pass

    t1 = threading.Thread(target=pump, args=(proc.stdout, out_lines, on_stdout), daemon=True)
    t2 = threading.Thread(target=pump, args=(proc.stderr, err_lines, on_stderr), daemon=True)
    t1.start()
    t2.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise ConversionError(f"{Path(cmd[0]).name} took too long and was stopped.")
    finally:
        t1.join(2)
        t2.join(2)
        if cancel:
            cancel.unregister(proc)
    if cancel:
        cancel.check()
    return proc.returncode, "".join(out_lines), "".join(err_lines)


def cache_dir() -> Path:
    if sys.platform == "darwin":
        d = Path.home() / "Library" / "Caches" / "FileConverter"
    else:
        d = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "file-converter"
    d.mkdir(parents=True, exist_ok=True)
    return d


_LO_LOCK = threading.Lock()


def _lo_convert(src: Path, fmt: str, dest: Path, cancel: CancelToken | None = None) -> Path:
    """Convert with LibreOffice in headless mode (uses its own private profile so
    it works even while LibreOffice is open)."""
    soffice = find_soffice()
    if not soffice:
        raise MissingTool(f"LibreOffice is needed to convert .{norm_ext(src.suffix)} files. "
                          f"See README for how to install it.")
    profile = cache_dir() / "lo_profile"
    with _LO_LOCK, tempfile.TemporaryDirectory(prefix="fc_lo_") as td:
        # Copy to a simple name so odd characters in the filename never confuse LibreOffice
        safe = re.sub(r"[^\w\- .]", "_", src.stem)[:80].strip() or "input"
        work_src = Path(td) / (safe + src.suffix.lower())
        shutil.copy2(src, work_src)
        outdir = Path(td) / "out"
        outdir.mkdir()
        cmd = [soffice, f"-env:UserInstallation={profile.as_uri()}", "--headless",
               "--norestore", "--nolockcheck", "--nodefault", "--nologo",
               "--convert-to", fmt, "--outdir", str(outdir), str(work_src)]
        rc, out, err = _run(cmd, cancel, timeout=600)
        produced = [p for p in outdir.iterdir() if p.is_file()]
        if not produced:
            detail = (err or out).strip().splitlines()[-1:] or ["no output"]
            raise ConversionError(f"LibreOffice couldn't convert this file ({detail[0][:160]}).")
        shutil.move(str(produced[0]), dest)
    return dest


def _textutil(src: Path, fmt: str, dest: Path, cancel: CancelToken | None = None) -> Path:
    exe = find_textutil()
    if not exe:
        raise MissingTool("LibreOffice is needed for this conversion. See README.")
    rc, out, err = _run([exe, "-convert", fmt, "-output", str(dest), str(src)], cancel, timeout=300)
    if rc != 0 or not dest.exists():
        raise ConversionError(f"macOS textutil failed: {(err or out).strip()[:200]}")
    return dest


# --------------------------------------------------------------------------
# Output naming
# --------------------------------------------------------------------------
def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    i = 1
    while True:
        cand = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not cand.exists():
            return cand
        i += 1


def _output_dir(src: Path, out_dir: Path | None) -> Path:
    d = Path(out_dir) if out_dir else src.parent
    d.mkdir(parents=True, exist_ok=True)
    if not os.access(d, os.W_OK):
        raise ConversionError(f"Can't save into “{d}”. Choose a different output folder.")
    return d


def _dest(src: Path, out_dir: Path | None, ext: str, stem: str | None = None) -> Path:
    return unique_path(_output_dir(src, out_dir) / f"{stem or src.stem}.{ext}")


# --------------------------------------------------------------------------
# Images
# --------------------------------------------------------------------------
_PIL_READY = False


def _pil():
    global _PIL_READY
    from PIL import Image
    if not _PIL_READY:
        Image.MAX_IMAGE_PIXELS = 400_000_000
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception:
            pass
        _PIL_READY = True
    return Image


def _pymupdf():
    try:
        import pymupdf
    except ImportError:  # older installs
        import fitz as pymupdf
    return pymupdf


def _has_alpha(img) -> bool:
    return img.mode in ("RGBA", "LA", "PA", "RGBa", "La") or (
        img.mode == "P" and "transparency" in img.info)


def _to_rgb(img, bg=(255, 255, 255)):
    """Flatten transparency onto white and return an RGB (or L) image."""
    Image = _pil()
    if _has_alpha(img):
        rgba = img.convert("RGBA")
        base = Image.new("RGB", rgba.size, bg)
        base.paste(rgba, mask=rgba.getchannel("A"))
        return base
    if img.mode in ("RGB", "L"):
        return img
    if img.mode.startswith("I"):
        return img.convert("I").point(lambda v: v * (1 / 256)).convert("L")
    return img.convert("RGB")


def _to_rgb_or_rgba(img):
    if _has_alpha(img):
        return img.convert("RGBA")
    out = _to_rgb(img)
    return out.convert("RGB") if out.mode != "RGB" else out


def _render_svg(src: Path, scale: float = 2.0):
    Image = _pil()
    pm = _pymupdf()
    doc = pm.open(str(src))
    pix = doc[0].get_pixmap(matrix=pm.Matrix(scale, scale), alpha=True)
    img = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)
    doc.close()
    return img


def _open_image(src: Path):
    """Open any supported image, applying the camera's rotation (EXIF orientation)."""
    Image = _pil()
    from PIL import ImageOps
    ext = norm_ext(src.suffix)
    if ext == "svg":
        return _render_svg(src)
    try:
        img = Image.open(src)
    except Exception as e:
        if ext == "heic" and find_sips():  # macOS fallback when pillow-heif is missing
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td) / "x.png"
                _run([find_sips(), "-s", "format", "png", str(src), "--out", str(tmp)])
                img = Image.open(tmp)
                img.load()
                return img
        raise ConversionError(f"Couldn't read this image ({e.__class__.__name__}).")
    if getattr(img, "n_frames", 1) == 1:
        try:
            t = ImageOps.exif_transpose(img)
            if t is not None:
                for k in ("icc_profile",):
                    if k in img.info and k not in t.info:
                        t.info[k] = img.info[k]
                img = t
        except Exception:
            pass
    return img


def _exif_bytes(img) -> bytes | None:
    try:
        ex = img.getexif()
        if len(ex):
            ex.pop(0x0112, None)  # orientation already applied to the pixels
            return ex.tobytes()
    except Exception:
        pass
    return None


def _frames(img) -> tuple[list, list[int]]:
    from PIL import ImageSequence
    frames, durations = [], []
    for fr in ImageSequence.Iterator(img):
        frames.append(fr.copy())
        durations.append(int(fr.info.get("duration", img.info.get("duration", 100)) or 100))
    return frames, durations


def save_image(img, dest: Path, fmt: str, opts: Options) -> Path:
    """Save a PIL image as `fmt`, handling color modes, transparency and metadata."""
    Image = _pil()
    q = max(1, min(100, int(opts.quality)))
    icc = img.info.get("icc_profile")
    if img.mode in ("CMYK", "YCbCr", "LAB", "I", "I;16", "I;16B", "I;16L", "F"):
        icc = None  # the pixels get converted to RGB, so the old profile no longer applies
    exif = _exif_bytes(img)
    meta = {}
    if icc:
        meta["icc_profile"] = icc
    if exif:
        meta["exif"] = exif

    animated = getattr(img, "n_frames", 1) > 1 and getattr(img, "is_animated", True)
    if animated and fmt in ("gif", "webp"):
        frames, durations = _frames(img)
        if fmt == "webp":
            frames = [f.convert("RGBA") for f in frames]
            frames[0].save(dest, "WEBP", save_all=True, append_images=frames[1:],
                           duration=durations, loop=0, quality=q)
        else:
            frames = [f.convert("RGBA") for f in frames]
            frames[0].save(dest, "GIF", save_all=True, append_images=frames[1:],
                           duration=durations, loop=0, disposal=2, optimize=False)
        return dest
    if animated:
        img.seek(0)
        img = img.copy()

    if fmt == "jpg":
        im = _to_rgb(img)
        im.save(dest, "JPEG", quality=q, optimize=True, **meta)
    elif fmt == "png":
        im = img if img.mode in ("1", "L", "LA", "P", "RGB", "RGBA", "I;16") else _to_rgb_or_rgba(img)
        im.save(dest, "PNG", **meta)
    elif fmt == "webp":
        im = _to_rgb_or_rgba(img)
        im.save(dest, "WEBP", quality=q, lossless=(q >= 100), method=4, **meta)
    elif fmt == "heic":
        try:
            import pillow_heif  # noqa: F401
        except ImportError:
            raise MissingTool("HEIC output needs the pillow-heif package (run install.sh again).")
        im = _to_rgb_or_rgba(img)
        im.save(dest, "HEIF", quality=q, **meta)
    elif fmt == "avif":
        from PIL import features
        if not features.check("avif"):
            raise MissingTool("This Pillow build can't write AVIF. Update Pillow (run install.sh again).")
        im = _to_rgb_or_rgba(img)
        im.save(dest, "AVIF", quality=q, **meta)
    elif fmt == "gif":
        im = img.convert("RGBA") if _has_alpha(img) else _to_rgb(img)
        im.save(dest, "GIF")
    elif fmt == "tiff":
        im = img if img.mode in ("1", "L", "LA", "P", "RGB", "RGBA", "CMYK", "I;16") else _to_rgb_or_rgba(img)
        im.save(dest, "TIFF", compression="tiff_lzw", **meta)
    elif fmt == "bmp":
        _to_rgb(img).save(dest, "BMP")
    elif fmt == "ico":
        im = img.convert("RGBA")
        side = max(im.size)
        square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        square.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
        sizes = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256) if s <= max(side, 16)]
        square.save(dest, "ICO", sizes=sizes)
    else:
        raise ConversionError(f"Can't save images as {fmt.upper()}.")
    return dest


def _image_pages(src: Path) -> list:
    """All pages of an image (multi-page TIFFs have several), for PDF output."""
    img = _open_image(src)
    if norm_ext(src.suffix) == "tiff" and getattr(img, "n_frames", 1) > 1:
        frames, _ = _frames(img)
        return frames
    if getattr(img, "n_frames", 1) > 1:
        img.seek(0)
        img = img.copy()
    return [img]


def _page_rect_for(w: int, h: int, opts: Options):
    """Page size (points) and the rectangle the image is drawn into."""
    pm = _pymupdf()
    if opts.page_size == "fit":
        scale = min(1.0, 792.0 / max(w, h))  # at most 11 inches on the long side
        pw, ph = max(36.0, w * scale), max(36.0, h * scale)
        return pw, ph, pm.Rect(0, 0, pw, ph)
    paper = pm.paper_rect("a4" if opts.page_size == "a4" else "letter")
    pw, ph = paper.width, paper.height
    if w > h:
        pw, ph = ph, pw
    m = 36.0
    box_w, box_h = pw - 2 * m, ph - 2 * m
    s = min(box_w / w, box_h / h)
    iw, ih = w * s, h * s
    x0, y0 = (pw - iw) / 2, (ph - ih) / 2
    return pw, ph, pm.Rect(x0, y0, x0 + iw, y0 + ih)


def _add_image_pages(doc, src: Path, opts: Options, cancel: CancelToken | None = None) -> None:
    lossless = norm_ext(src.suffix) in ("png", "gif", "bmp", "ico", "svg")
    for img in _image_pages(src):
        if cancel:
            cancel.check()
        rgb = _to_rgb(img)
        buf = io.BytesIO()
        if lossless:
            rgb.save(buf, "PNG")
        else:
            rgb.save(buf, "JPEG", quality=max(1, min(100, opts.quality)), optimize=True)
        pw, ph, rect = _page_rect_for(rgb.width, rgb.height, opts)
        page = doc.new_page(width=pw, height=ph)
        page.insert_image(rect, stream=buf.getvalue())


def convert_image(src: Path, target: str, out_dir, opts: Options, cancel=None, progress=None) -> list[Path]:
    if target == "pdf":
        pm = _pymupdf()
        doc = pm.open()
        _add_image_pages(doc, src, opts, cancel)
        dest = _dest(src, out_dir, "pdf")
        doc.save(dest, garbage=3, deflate=True)
        doc.close()
        return [dest]
    img = _open_image(src)
    dest = _dest(src, out_dir, target)
    try:
        save_image(img, dest, target, opts)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    return [dest]


def convert_vector(src: Path, target: str, out_dir, opts: Options, cancel=None, progress=None) -> list[Path]:
    if target == "pdf":
        pm = _pymupdf()
        doc = pm.open(str(src))
        data = doc.convert_to_pdf()
        dest = _dest(src, out_dir, "pdf")
        dest.write_bytes(data)
        return [dest]
    return convert_image(src, target, out_dir, opts, cancel, progress)


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------
def _pdf_to_images(pdf_path: Path, stem: str, base_src: Path, target: str, out_dir, opts: Options,
                   cancel=None, progress=None) -> list[Path]:
    Image = _pil()
    pm = _pymupdf()
    doc = pm.open(str(pdf_path))
    if doc.needs_pass:
        raise ConversionError("This PDF is password-protected.")
    n = doc.page_count
    if n == 0:
        raise ConversionError("This PDF has no pages.")
    outdir = _output_dir(base_src, out_dir)
    if n > 1:
        folder = unique_path(outdir / f"{stem} ({target.upper()} pages)")
        folder.mkdir(parents=True)
    outputs = []
    width = len(str(n))
    for i, page in enumerate(doc):
        if cancel:
            cancel.check()
        pix = page.get_pixmap(dpi=opts.dpi, alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        if n == 1:
            dest = unique_path(outdir / f"{stem}.{target}")
        else:
            dest = folder / f"{stem} - page {i + 1:0{width}d}.{target}"
        save_image(img, dest, target, opts)
        outputs.append(dest)
        if progress:
            progress(int((i + 1) * 100 / n))
    doc.close()
    return outputs


def convert_pdf(src: Path, target: str, out_dir, opts: Options, cancel=None, progress=None) -> list[Path]:
    pm = _pymupdf()
    if target in IMAGE_TARGETS and target != "pdf":
        return _pdf_to_images(src, src.stem, src, target, out_dir, opts, cancel, progress)
    if target == "txt":
        doc = pm.open(str(src))
        parts = []
        for i, page in enumerate(doc):
            parts.append(page.get_text().rstrip())
        dest = _dest(src, out_dir, "txt")
        dest.write_text("\n\n".join(parts).strip() + "\n", encoding="utf-8")
        return [dest]
    if target == "docx":
        saved = getattr(pm, "_g_out_message", None)
        try:
            pm._g_out_message = None  # hide pdf2docx's harmless "fitz is deprecated" notice
            from pdf2docx import Converter
        except ImportError:
            raise MissingTool("PDF → Word needs the pdf2docx package (run install.sh again).")
        finally:
            pm._g_out_message = saved
            logging.getLogger().setLevel(logging.WARNING)  # pdf2docx turns on chatty INFO logs
        dest = _dest(src, out_dir, "docx")
        cv = Converter(str(src))
        try:
            cv.convert(str(dest))
        except Exception as e:
            dest.unlink(missing_ok=True)
            raise ConversionError(f"Couldn't rebuild this PDF as Word ({e}).")
        finally:
            cv.close()
        return [dest]
    if target == "pdf":  # re-save: cleans up and often shrinks the file
        doc = pm.open(str(src))
        dest = _dest(src, out_dir, "pdf", stem=f"{src.stem} (optimized)")
        doc.save(dest, garbage=4, deflate=True, clean=True)
        return [dest]
    raise ConversionError(f"Can't convert PDF to {target.upper()}.")


# --------------------------------------------------------------------------
# HTML helpers (used for Word, Markdown, text and table conversions)
# --------------------------------------------------------------------------
BASE_CSS = """
body { font-family: Helvetica, Arial, sans-serif; font-size: 11pt; line-height: 1.4; color: #111; }
h1 { font-size: 22pt; margin: 0 0 8pt 0; } h2 { font-size: 16pt; margin: 14pt 0 6pt 0; }
h3 { font-size: 13pt; margin: 12pt 0 4pt 0; } h4, h5, h6 { font-size: 11pt; }
p { margin: 0 0 7pt 0; }
table { border-collapse: collapse; margin: 6pt 0 10pt 0; }
th, td { border: 1px solid #999; padding: 3pt 6pt; text-align: left; vertical-align: top; }
th { background-color: #eee; font-weight: bold; }
pre, code { font-family: Courier, monospace; font-size: 9.5pt; }
pre { background-color: #f4f4f4; padding: 6pt; white-space: pre-wrap; }
blockquote { margin-left: 18pt; color: #444; font-style: italic; }
img { max-width: 100%; }
"""

HTML_FILE_CSS = BASE_CSS + """
body { max-width: 820px; margin: 40px auto; padding: 0 20px; }
"""


def html_page(body: str, title: str, css: str = HTML_FILE_CSS) -> str:
    return (f"<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
            f"<title>{html_lib.escape(title)}</title><style>{css}</style></head>\n"
            f"<body>\n{body}\n</body></html>\n")


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def text_to_html_body(text: str) -> str:
    paras = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    out = []
    for p in paras:
        if not p.strip():
            continue
        esc = html_lib.escape(p).replace("\t", "&nbsp;" * 4).replace("  ", " &nbsp;")
        out.append("<p>" + esc.replace("\n", "<br/>") + "</p>")
    return "\n".join(out)


def markdown_to_html_body(text: str) -> str:
    try:
        import markdown
        return markdown.markdown(text, extensions=["extra", "sane_lists"])
    except ImportError:
        return text_to_html_body(text)


def html_to_pdf(html_text: str, dest: Path, base_dir: Path | None = None,
                landscape: bool = False, cancel=None) -> Path:
    pm = _pymupdf()
    # Story takes the body content; strip a <style> block we may have added ourselves
    body = re.sub(r"(?is)<style.*?</style>", "", html_text)
    story = pm.Story(html=body, user_css=BASE_CSS, archive=str(base_dir) if base_dir else None)
    mediabox = pm.paper_rect("letter-l" if landscape else "letter")
    where = mediabox + (54, 54, -54, -54)
    writer = pm.DocumentWriter(str(dest))
    more, pages = True, 0
    try:
        while more:
            if cancel:
                cancel.check()
            dev = writer.begin_page(mediabox)
            more, _ = story.place(where)
            story.draw(dev)
            writer.end_page()
            pages += 1
            if pages > 5000:
                break
    finally:
        writer.close()
    return dest


class _HtmlToText(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre",
             "table", "ul", "ol", "blockquote", "section", "article", "header", "footer", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.pre = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "title", "head"):
            self.skip += 1
        elif tag == "li":
            self.out.append("\n• ")
        elif tag in ("td", "th"):
            self.out.append("\t")
        elif tag == "pre":
            self.pre += 1
            self.out.append("\n")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "title", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
            self.out.append("\n")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self.skip:
            return
        self.out.append(data if self.pre else re.sub(r"\s+", " ", data))

    def text(self) -> str:
        t = "".join(self.out)
        t = re.sub(r"[ \t]+\n", "\n", t)
        t = re.sub(r"\n{3,}", "\n\n", t)
        return t.strip() + "\n"


def html_to_text(html_text: str) -> str:
    p = _HtmlToText()
    p.feed(html_text)
    return p.text()


class _HtmlToDocx(HTMLParser):
    """Small HTML → Word builder (headings, paragraphs, lists, bold/italic,
    code, quotes, tables, images). Good for Markdown / HTML / text input."""

    INLINE = {"strong", "b", "em", "i", "u", "code", "kbd", "tt", "s", "del", "strike",
              "sup", "sub", "a", "mark", "span", "small"}
    BLOCKS = {"p", "div", "section", "article", "header", "footer", "main", "li", "h1", "h2",
              "h3", "h4", "h5", "h6", "pre", "figure", "figcaption", "dt", "dd", "nav", "aside"}

    def __init__(self, doc, base_dir: Path | None):
        super().__init__(convert_charrefs=True)
        self.doc = doc
        self.base_dir = base_dir
        self.par = None
        self.fmt: list[str] = []
        self.lists: list[str] = []
        self.pre = 0
        self.quote = 0
        self.skip = 0
        self.table: list[list[list]] | None = None
        self.cell: list | None = None

    def _new_par(self, style=None):
        try:
            self.par = self.doc.add_paragraph(style=style)
        except KeyError:
            self.par = self.doc.add_paragraph()
        return self.par

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("style", "script", "title"):
            self.skip += 1
            return
        if tag == "table":
            self.table = []
            return
        if self.table is not None:
            if tag == "tr":
                self.table.append([])
            elif tag in ("td", "th"):
                self.cell = [[], tag == "th"]
            elif tag == "br" and self.cell is not None:
                self.cell[0].append("\n")
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.par = self.doc.add_heading("", level=int(tag[1]))
        elif tag == "p":
            self._new_par("Quote" if self.quote else None)
        elif tag in ("ul", "ol"):
            self.lists.append(tag)
            self.par = None
        elif tag == "li":
            depth = max(1, len(self.lists))
            base = "List Number" if (self.lists and self.lists[-1] == "ol") else "List Bullet"
            self._new_par(base if depth == 1 else f"{base} {min(depth, 3)}")
        elif tag == "pre":
            self.pre += 1
            self._new_par()
        elif tag == "blockquote":
            self.quote += 1
            self.par = None
        elif tag == "br":
            if self.par is not None:
                self.par.add_run().add_break()
        elif tag == "hr":
            self._new_par()
            self.par = None
        elif tag == "img":
            self._add_image(a.get("src") or "")
        elif tag in self.INLINE:
            self.fmt.append(tag)
        elif tag in self.BLOCKS:
            self.par = None

    def handle_endtag(self, tag):
        if tag in ("style", "script", "title"):
            self.skip = max(0, self.skip - 1)
            return
        if self.table is not None:
            if tag in ("td", "th") and self.cell is not None:
                if not self.table:
                    self.table.append([])
                self.table[-1].append(self.cell)
                self.cell = None
            elif tag == "table":
                self._flush_table()
            return
        if tag in self.INLINE:
            for i in range(len(self.fmt) - 1, -1, -1):
                if self.fmt[i] == tag:
                    del self.fmt[i]
                    break
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self.par = None
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
            self.par = None
        elif tag == "blockquote":
            self.quote = max(0, self.quote - 1)
            self.par = None
        elif tag in self.BLOCKS or tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.par = None

    def handle_data(self, data):
        if self.skip:
            return
        if self.cell is not None:
            self.cell[0].append(data)
            return
        if self.table is not None:
            return
        if not self.pre:
            data = re.sub(r"\s+", " ", data)
            if self.par is None:
                if not data.strip():
                    return
                data = data.lstrip()
        if self.par is None:
            self._new_par("Quote" if self.quote else None)
        run = self.par.add_run(data)
        f = set(self.fmt)
        if f & {"strong", "b"}:
            run.bold = True
        if f & {"em", "i"}:
            run.italic = True
        if f & {"u", "a"}:
            run.underline = True
        if f & {"s", "del", "strike"}:
            run.font.strike = True
        if "sup" in f:
            run.font.superscript = True
        if "sub" in f:
            run.font.subscript = True
        if self.pre or f & {"code", "kbd", "tt"}:
            run.font.name = "Courier New"

    def _flush_table(self):
        rows = [r for r in (self.table or []) if r]
        self.table = None
        self.cell = None
        if not rows:
            return
        ncols = max(len(r) for r in rows)
        t = self.doc.add_table(rows=len(rows), cols=ncols)
        try:
            t.style = "Table Grid"
        except Exception:
            pass
        for ri, r in enumerate(rows):
            for ci, (parts, is_header) in enumerate(r):
                text = re.sub(r"[ \t\r\f\v]+", " ", "".join(parts)).strip()
                cell = t.cell(ri, ci)
                cell.text = ""
                run = cell.paragraphs[0].add_run(text)
                if is_header:
                    run.bold = True
        self.doc.add_paragraph()
        self.par = None

    def _add_image(self, src: str):
        from docx.shared import Inches
        data = None
        try:
            if src.startswith("data:"):
                data = base64.b64decode(src.split(",", 1)[1])
            elif src and not re.match(r"^[a-z]+://", src) and self.base_dir:
                p = (self.base_dir / src).resolve()
                if p.exists():
                    data = p.read_bytes()
        except Exception:
            data = None
        if not data:
            return
        try:
            Image = _pil()
            im = Image.open(io.BytesIO(data))
            if im.format not in ("PNG", "JPEG", "GIF", "BMP", "TIFF"):
                buf = io.BytesIO()
                _to_rgb_or_rgba(im).save(buf, "PNG")
                data = buf.getvalue()
            width_in = min(6.0, im.width / 96.0)
            self.doc.add_picture(io.BytesIO(data), width=Inches(width_in))
            self.par = None
        except Exception:
            pass


def html_to_docx(html_text: str, dest: Path, base_dir: Path | None = None) -> Path:
    from docx import Document
    doc = Document()
    _HtmlToDocx(doc, base_dir).feed(html_text)
    doc.save(dest)
    return dest


# --------------------------------------------------------------------------
# Word processing documents
# --------------------------------------------------------------------------
def _docx_to_html_body(src: Path) -> str:
    import mammoth
    style_map = "p[style-name='Title'] => h1.title:fresh\np[style-name='Subtitle'] => h2.subtitle:fresh"
    with open(src, "rb") as f:
        result = mammoth.convert_to_html(f, style_map=style_map)
    return result.value


def _as_docx(src: Path, tmpdir: Path, cancel=None) -> Path:
    """Get a .docx version of any word-processing file (for the pure-Python paths)."""
    if norm_ext(src.suffix) == "docx":
        return src
    dest = tmpdir / (src.stem + ".docx")
    if find_soffice():
        return _lo_convert(src, "docx", dest, cancel)
    if find_textutil() and norm_ext(src.suffix) in ("doc", "odt", "rtf"):
        return _textutil(src, "docx", dest, cancel)
    raise MissingTool(f"LibreOffice is needed to open .{norm_ext(src.suffix)} files. See README.")


def document_to_pdf(src: Path, dest: Path, cancel=None) -> Path:
    """Word/ODT/RTF/Pages → PDF. LibreOffice gives the most faithful layout;
    without it, .docx files still convert via a built-in HTML renderer."""
    if find_soffice():
        return _lo_convert(src, "pdf", dest, cancel)
    with tempfile.TemporaryDirectory() as td:
        docx = _as_docx(src, Path(td), cancel)
        return html_to_pdf(_docx_to_html_body(docx), dest, cancel=cancel)


def convert_word(src: Path, target: str, out_dir, opts: Options, cancel=None, progress=None) -> list[Path]:
    if target == "pdf":
        dest = _dest(src, out_dir, "pdf")
        try:
            document_to_pdf(src, dest, cancel)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        return [dest]
    if target in ("png", "jpg"):
        with tempfile.TemporaryDirectory() as td:
            pdf = document_to_pdf(src, Path(td) / "doc.pdf", cancel)
            return _pdf_to_images(pdf, src.stem, src, target, out_dir, opts, cancel, progress)
    if target in ("docx", "odt", "rtf"):
        dest = _dest(src, out_dir, target)
        if find_soffice():
            return [_lo_convert(src, target, dest, cancel)]
        if find_textutil() and norm_ext(src.suffix) in ("docx", "doc", "odt", "rtf"):
            return [_textutil(src, target, dest, cancel)]
        raise MissingTool(f"LibreOffice is needed to make .{target} files. See README.")
    if target in ("txt", "html"):
        with tempfile.TemporaryDirectory() as td:
            docx = _as_docx(src, Path(td), cancel)
            dest = _dest(src, out_dir, target)
            if target == "txt":
                import mammoth
                with open(docx, "rb") as f:
                    text = mammoth.extract_raw_text(f).value
                text = re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"
                dest.write_text(text, encoding="utf-8")
            else:
                dest.write_text(html_page(_docx_to_html_body(docx), src.stem), encoding="utf-8")
            return [dest]
    raise ConversionError(f"Can't convert .{norm_ext(src.suffix)} to {target.upper()}.")


# --------------------------------------------------------------------------
# Text / Markdown / HTML
# --------------------------------------------------------------------------
def _text_like_to_html(src: Path) -> str:
    ext = norm_ext(src.suffix)
    text = read_text(src)
    if ext == "md":
        return markdown_to_html_body(text)
    if ext == "html":
        return text
    return text_to_html_body(text)


def convert_text(src: Path, target: str, out_dir, opts: Options, cancel=None, progress=None) -> list[Path]:
    ext = norm_ext(src.suffix)
    html_text = _text_like_to_html(src)
    dest = _dest(src, out_dir, target)
    if target == "pdf":
        html_to_pdf(html_text, dest, base_dir=src.parent, cancel=cancel)
    elif target == "docx":
        html_to_docx(html_text, dest, base_dir=src.parent)
    elif target == "html":
        dest.write_text(html_page(html_text, src.stem), encoding="utf-8")
    elif target == "txt":
        dest.write_text(html_to_text(html_text) if ext == "html" else read_text(src), encoding="utf-8")
    else:
        raise ConversionError(f"Can't convert .{ext} to {target.upper()}.")
    return [dest]


# --------------------------------------------------------------------------
# Spreadsheets / data
# --------------------------------------------------------------------------
_INT_RE = re.compile(r"^-?(0|[1-9]\d{0,14})$")
_FLOAT_RE = re.compile(r"^-?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?$")


def _typed(v):
    """'42' -> 42, '3.5' -> 3.5, anything else unchanged (keeps zip codes like 02139 as text)."""
    if not isinstance(v, str):
        return v
    s = v.strip()
    if _INT_RE.match(s):
        return int(s)
    if _FLOAT_RE.match(s) and not re.match(r"^-?0\d", s):
        try:
            return float(s)
        except ValueError:
            return v
    return v


def _cell_str(v) -> str:
    if v is None:
        return ""
    if hasattr(v, "isoformat"):
        s = v.isoformat()
        return s[:-9] if s.endswith("T00:00:00") else s.replace("T", " ")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _read_tables(src: Path, cancel=None) -> list[tuple[str, list[list]]]:
    ext = norm_ext(src.suffix)
    if ext in ("csv", "tsv"):
        text = read_text(src)
        if ext == "tsv":
            delim = "\t"
        else:
            try:
                delim = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|").delimiter
            except csv.Error:
                delim = ","
        rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim)]
        return [(src.stem, rows)]
    if ext == "json":
        try:
            data = json.loads(read_text(src))
        except json.JSONDecodeError as e:
            raise ConversionError(f"This isn't valid JSON ({e.msg}, line {e.lineno}).")
        return _json_to_tables(data, src.stem)
    if ext in ("xls", "ods", "numbers"):
        with tempfile.TemporaryDirectory() as td:
            x = _lo_convert(src, "xlsx", Path(td) / "sheet.xlsx", cancel)
            return _read_xlsx(x)
    return _read_xlsx(src)


def _read_xlsx(path: Path) -> list[tuple[str, list[list]]]:
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        while rows and all(v is None or v == "" for v in rows[-1]):
            rows.pop()
        if rows:
            width = max((max((i + 1 for i, v in enumerate(r) if v not in (None, "")), default=0)
                         for r in rows), default=0)
            rows = [r[:width] for r in rows]
        out.append((ws.title, rows))
    wb.close()
    return out


def _json_to_tables(data, name: str) -> list[tuple[str, list[list]]]:
    def records(lst):
        if all(isinstance(x, dict) for x in lst):
            keys: list[str] = []
            for rec in lst:
                for k in rec:
                    if k not in keys:
                        keys.append(k)
            rows = [keys]
            for rec in lst:
                rows.append([json.dumps(rec[k]) if isinstance(rec.get(k), (dict, list))
                             else rec.get(k) for k in keys])
            return rows
        if all(isinstance(x, list) for x in lst):
            return [list(x) for x in lst]
        return [["value"]] + [[x] for x in lst]

    if isinstance(data, list):
        return [(name, records(data))]
    if isinstance(data, dict):
        lists = {k: v for k, v in data.items() if isinstance(v, list)}
        if lists and len(lists) == len(data):
            return [(k, records(v)) for k, v in lists.items()]
        if len(lists) == 1:
            k, v = next(iter(lists.items()))
            return [(k, records(v))]
        return [(name, [["key", "value"]] + [[k, json.dumps(v) if isinstance(v, (dict, list)) else v]
                                             for k, v in data.items()])]
    raise ConversionError("This JSON doesn't contain a table (expected a list of records).")


def _tables_html(tables, title: str) -> str:
    parts = []
    for name, rows in tables:
        if len(tables) > 1:
            parts.append(f"<h2>{html_lib.escape(str(name))}</h2>")
        if not rows:
            parts.append("<p><i>(empty)</i></p>")
            continue
        ncols = max(len(r) for r in rows)
        h = ["<table>"]
        for ri, r in enumerate(rows):
            tag = "th" if ri == 0 else "td"
            cells = "".join(f"<{tag}>{html_lib.escape(_cell_str(v))}</{tag}>"
                            for v in list(r) + [None] * (ncols - len(r)))
            h.append(f"<tr>{cells}</tr>")
        h.append("</table>")
        parts.append("\n".join(h))
    return "\n".join(parts)


def _write_xlsx(tables, dest: Path, from_text: bool) -> None:
    import openpyxl
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    used = set()
    for name, rows in tables:
        title = re.sub(r"[\[\]\*\?/\\:]", "_", str(name))[:31] or "Sheet"
        base, i = title, 2
        while title in used:
            title = f"{base[:28]}_{i}"
            i += 1
        used.add(title)
        ws = wb.create_sheet(title)
        widths: dict[int, int] = {}
        for r in rows:
            vals = [_typed(v) if from_text else v for v in r]
            ws.append(vals)
            for ci, v in enumerate(vals, 1):
                widths[ci] = max(widths.get(ci, 0), len(_cell_str(v)))
        if rows:
            for c in ws[1]:
                c.font = Font(bold=True)
            ws.freeze_panes = "A2"
        for ci, w in widths.items():
            ws.column_dimensions[get_column_letter(ci)].width = min(60, max(8, w + 2))
    if not wb.worksheets:
        wb.create_sheet("Sheet1")
    wb.save(dest)


def convert_sheet(src: Path, target: str, out_dir, opts: Options, cancel=None, progress=None) -> list[Path]:
    ext = norm_ext(src.suffix)
    lo_native = ext in ("xlsx", "xlsm", "xls", "ods", "numbers")
    if target == "ods" or (target in ("pdf", "xlsx") and lo_native and find_soffice()):
        dest = _dest(src, out_dir, target)
        return [_lo_convert(src, target, dest, cancel)]

    tables = _read_tables(src, cancel)
    from_text = ext in ("csv", "tsv")
    if target in ("csv", "tsv"):
        outputs = []
        multi = len(tables) > 1
        for name, rows in tables:
            stem = f"{src.stem} - {name}" if multi else src.stem
            dest = _dest(src, out_dir, target, stem=re.sub(r'[/:\\]', "_", stem))
            with open(dest, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f, delimiter="\t" if target == "tsv" else ",")
                for r in rows:
                    w.writerow([_cell_str(v) for v in r])
            outputs.append(dest)
        return outputs
    if target == "xlsx":
        dest = _dest(src, out_dir, "xlsx")
        _write_xlsx(tables, dest, from_text)
        return [dest]
    if target == "json":
        def recs(rows):
            if not rows:
                return []
            header = [(_cell_str(h) or f"column{i + 1}") for i, h in enumerate(rows[0])]
            out = []
            for r in rows[1:]:
                vals = [(_typed(v) if from_text else (_cell_str(v) if hasattr(v, "isoformat") else v))
                        for v in r]
                vals += [None] * (len(header) - len(vals))
                out.append(dict(zip(header, vals)))
            return out
        data = recs(tables[0][1]) if len(tables) == 1 else {n: recs(r) for n, r in tables}
        dest = _dest(src, out_dir, "json")
        dest.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return [dest]
    if target == "html":
        dest = _dest(src, out_dir, "html")
        dest.write_text(html_page(_tables_html(tables, src.stem), src.stem), encoding="utf-8")
        return [dest]
    if target == "pdf":
        ncols = max((max((len(r) for r in rows), default=0) for _, rows in tables), default=0)
        dest = _dest(src, out_dir, "pdf")
        html_to_pdf(_tables_html(tables, src.stem), dest, landscape=ncols > 6, cancel=cancel)
        return [dest]
    raise ConversionError(f"Can't convert .{ext} to {target.upper()}.")


# --------------------------------------------------------------------------
# Presentations & e-books
# --------------------------------------------------------------------------
def convert_slides(src: Path, target: str, out_dir, opts: Options, cancel=None, progress=None) -> list[Path]:
    if not find_soffice():
        raise MissingTool("LibreOffice is needed for presentations (PowerPoint / Keynote). See README.")
    if target in ("pdf", "pptx"):
        dest = _dest(src, out_dir, target)
        return [_lo_convert(src, target, dest, cancel)]
    if target in ("png", "jpg"):
        with tempfile.TemporaryDirectory() as td:
            pdf = _lo_convert(src, "pdf", Path(td) / "slides.pdf", cancel)
            return _pdf_to_images(pdf, src.stem, src, target, out_dir, opts, cancel, progress)
    raise ConversionError(f"Can't convert presentations to {target.upper()}.")


def convert_ebook(src: Path, target: str, out_dir, opts: Options, cancel=None, progress=None) -> list[Path]:
    pm = _pymupdf()
    doc = pm.open(str(src))
    dest = _dest(src, out_dir, target)
    if target == "pdf":
        dest.write_bytes(doc.convert_to_pdf())
    elif target == "txt":
        dest.write_text("\n\n".join(p.get_text().strip() for p in doc) + "\n", encoding="utf-8")
    else:
        raise ConversionError(f"Can't convert e-books to {target.upper()}.")
    return [dest]


# --------------------------------------------------------------------------
# Audio & video (ffmpeg)
# --------------------------------------------------------------------------
_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")

AUDIO_CODECS = {
    "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
    "m4a": ["-c:a", "aac", "-b:a", "192k"],
    "aac": ["-c:a", "aac", "-b:a", "192k", "-f", "adts"],
    "wav": ["-c:a", "pcm_s16le"],
    "aiff": ["-c:a", "pcm_s16be"],
    "flac": ["-c:a", "flac"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "6"],
    "opus": ["-c:a", "libopus", "-b:a", "128k"],
}

VIDEO_CODECS = {
    "mp4": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-sn"],
    "mov": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-sn"],
    "mkv": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k"],
    "webm": ["-c:v", "libvpx-vp9", "-crf", "33", "-b:v", "0", "-row-mt", "1",
             "-deadline", "good", "-cpu-used", "4", "-pix_fmt", "yuv420p",
             "-c:a", "libopus", "-b:a", "128k", "-sn"],
    "avi": ["-c:v", "mpeg4", "-q:v", "4", "-c:a", "libmp3lame", "-b:a", "192k", "-sn"],
    "gif": ["-vf", "fps=12,scale='min(480,iw)':-1:flags=lanczos,split[a][b];"
                   "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4",
            "-loop", "0", "-an"],
}


def _ffmpeg_error(stderr: str) -> str:
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    keep = [ln for ln in lines if not ln.startswith(("built with", "configuration:", "lib", "Input #",
                                                     "Output #", "Stream", "Metadata", "Duration"))]
    msg = (keep or lines or ["unknown error"])[-1]
    if "does not contain any stream" in stderr:
        msg = "this file has no audio/video track that can go into that format."
    return f"ffmpeg: {msg[:220]}"


def convert_media(src: Path, target: str, out_dir, opts: Options, cancel=None, progress=None) -> list[Path]:
    exe = find_ffmpeg()
    if not exe:
        raise MissingTool("ffmpeg is needed for audio/video. Install it with: brew install ffmpeg")
    if target in AUDIO_CODECS:
        out_args = ["-vn", "-map_metadata", "0", *AUDIO_CODECS[target]]
    elif target in VIDEO_CODECS:
        if kind_of(src) == "audio":
            raise ConversionError("Can't turn an audio file into a video.")
        out_args = ["-map_metadata", "0", *VIDEO_CODECS[target]] if target != "gif" else VIDEO_CODECS[target]
    else:
        raise ConversionError(f"Can't convert media to {target.upper()}.")
    dest = _dest(src, out_dir, target)
    duration = [0.0]

    def on_err(line: str):
        if not duration[0]:
            m = _DUR_RE.search(line)
            if m:
                h, mnt, s = m.groups()
                duration[0] = int(h) * 3600 + int(mnt) * 60 + float(s)

    def on_out(line: str):
        if progress and duration[0] and line.startswith(("out_time_us=", "out_time_ms=")):
            try:
                us = int(line.split("=", 1)[1])
                progress(max(0, min(99, int(us / 1e6 / duration[0] * 100))))
            except ValueError:
                pass

    cmd = [exe, "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats",
           "-i", str(src), *out_args, str(dest)]
    try:
        rc, _, err = _run(cmd, cancel, on_stdout=on_out, on_stderr=on_err)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    if rc != 0 or not dest.exists() or dest.stat().st_size == 0:
        dest.unlink(missing_ok=True)
        raise ConversionError(_ffmpeg_error(err))
    return [dest]


# --------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------
_DISPATCH = {
    "image": convert_image, "vector": convert_vector, "pdf": convert_pdf, "word": convert_word,
    "text": convert_text, "sheet": convert_sheet, "slides": convert_slides,
    "ebook": convert_ebook, "audio": convert_media, "video": convert_media,
}


def convert_file(src, target: str, opts: Options | None = None, out_dir=None,
                 cancel: CancelToken | None = None, progress: Progress = None) -> list[Path]:
    """Convert one file. Returns the list of files written."""
    src = Path(src)
    opts = opts or Options()
    target = norm_ext(target)
    if not src.exists():
        raise ConversionError("File not found.")
    kind = kind_of(src)
    if kind is None:
        raise ConversionError(f"Unsupported file type: .{src.suffix.lstrip('.') or '?'}")
    if target not in targets_for(src):
        raise ConversionError(f"Can't convert .{norm_ext(src.suffix)} to {target.upper()}.")
    if cancel:
        cancel.check()
    try:
        return _DISPATCH[kind](src, target, out_dir, opts, cancel, progress)
    except (ConversionError, KeyboardInterrupt):
        raise
    except MemoryError:
        raise ConversionError("Ran out of memory on this file.")
    except Exception as e:  # turn library errors into readable messages
        raise ConversionError(f"{e.__class__.__name__}: {e}") from e


def append_as_pdf(merged, src: Path, opts: Options, cancel=None) -> None:
    """Add a file's pages to an open PyMuPDF document (for "Combine into one PDF")."""
    pm = _pymupdf()
    kind = kind_of(src)
    if kind == "image":
        _add_image_pages(merged, src, opts, cancel)
    elif kind == "pdf":
        with pm.open(str(src)) as d:
            if d.needs_pass:
                raise ConversionError("This PDF is password-protected.")
            merged.insert_pdf(d)
    elif kind in ("vector", "ebook"):
        with pm.open(str(src)) as d:
            with pm.open("pdf", d.convert_to_pdf()) as p:
                merged.insert_pdf(p)
    else:
        with tempfile.TemporaryDirectory() as td:
            outs = convert_file(src, "pdf", opts, out_dir=Path(td), cancel=cancel)
            with pm.open(str(outs[0])) as p:
                merged.insert_pdf(p)


@dataclass
class JobResult:
    src: Path
    outputs: list[Path] = field(default_factory=list)
    error: str | None = None
    skipped: bool = False


def run_batch(files, target: str, opts: Options | None = None, out_dir=None,
              cancel: CancelToken | None = None,
              on_event: Callable[..., None] | None = None) -> tuple[list[JobResult], Path | None]:
    """Convert many files. Events sent to on_event(kind, index, payload):
    start, progress(int), done(list[Path]), error(str), skip(str), combined(Path)."""
    opts = opts or Options()
    files = [Path(f) for f in files]
    target = norm_ext(target)
    emit = on_event or (lambda *a: None)
    results = [JobResult(f) for f in files]
    combined: Path | None = None

    if target == "pdf" and opts.combine_pdf and len(files) > 1:
        pm = _pymupdf()
        merged = pm.open()
        for i, f in enumerate(files):
            if cancel and cancel.cancelled:
                break
            if "pdf" not in targets_for(f) and kind_of(f) != "pdf":
                results[i].skipped = True
                results[i].error = f"Can't put .{norm_ext(f.suffix)} files in a PDF"
                emit("skip", i, results[i].error)
                continue
            emit("start", i, None)
            try:
                append_as_pdf(merged, f, opts, cancel)
                emit("done", i, [])
            except Cancelled:
                break
            except Exception as e:
                results[i].error = str(e)
                emit("error", i, str(e))
        if merged.page_count and not (cancel and cancel.cancelled):
            first_ok = next((r.src for r in results if not r.error), files[0])
            dest = unique_path(_output_dir(first_ok, out_dir) / "Combined.pdf")
            merged.save(dest, garbage=3, deflate=True)
            combined = dest
            for r in results:
                if not r.error:
                    r.outputs = [dest]
            emit("combined", -1, dest)
        merged.close()
        return results, combined

    for i, f in enumerate(files):
        if cancel and cancel.cancelled:
            break
        if target not in targets_for(f):
            results[i].skipped = True
            results[i].error = (f"Already {target.upper()}" if norm_ext(f.suffix) == target else
                                f"Can't convert .{norm_ext(f.suffix) or '?'} to {target.upper()}")
            emit("skip", i, results[i].error)
            continue
        emit("start", i, None)
        try:
            outs = convert_file(f, target, opts, out_dir, cancel,
                                progress=lambda p, i=i: emit("progress", i, p))
            results[i].outputs = outs
            emit("done", i, outs)
        except Cancelled:
            results[i].error = "Cancelled"
            emit("error", i, "Cancelled")
            break
        except Exception as e:
            results[i].error = str(e)
            emit("error", i, str(e))
    return results, combined


def supported_summary() -> list[tuple[str, str, str]]:
    """(category, inputs, outputs) rows for the Help → Supported Formats window."""
    rows = []
    for label, exts in [("Images", IMAGE_EXTS | {"jpeg"}), ("Vector", VECTOR_EXTS), ("PDF", PDF_EXTS),
                        ("Documents", WORD_EXTS), ("Text / Markdown / Web", TEXT_EXTS),
                        ("Spreadsheets & data", SHEET_EXTS), ("Presentations", SLIDE_EXTS),
                        ("E-books", EBOOK_EXTS), ("Audio", AUDIO_EXTS), ("Video", VIDEO_EXTS)]:
        outs: list[str] = []
        for e in sorted(exts):
            for t in targets_for(f"x.{e}"):
                if t not in outs:
                    outs.append(t)
        outs.sort(key=lambda t: TARGET_ORDER.index(t) if t in TARGET_ORDER else 99)
        rows.append((label, ", ".join(sorted(exts)), ", ".join(outs)))
    return rows


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def _main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="File Converter (command line)")
    ap.add_argument("files", nargs="*")
    ap.add_argument("--to", "-t", help="target format, e.g. pdf, jpg, docx, mp3")
    ap.add_argument("--out", "-o", help="output folder (default: next to each file)")
    ap.add_argument("--quality", "-q", type=int, default=90)
    ap.add_argument("--dpi", type=int, default=150)
    ap.add_argument("--page-size", choices=["letter", "a4", "fit"], default="letter")
    ap.add_argument("--combine", action="store_true", help="merge into one PDF")
    ap.add_argument("--list", action="store_true", help="show what each file can become")
    ap.add_argument("--tools", action="store_true", help="show installed helper programs")
    a = ap.parse_args(argv)

    if a.tools:
        for k, v in tool_status().items():
            print(f"  {'✓' if v else '✗'} {k}: {v or 'not found'}")
        return 0
    if a.list:
        for f in a.files:
            print(f"{f}: {', '.join(targets_for(f)) or 'unsupported'}")
        return 0
    if not a.files or not a.to:
        ap.print_help()
        return 1
    opts = Options(quality=a.quality, dpi=a.dpi, page_size=a.page_size, combine_pdf=a.combine)

    def ev(kind, i, payload):
        name = Path(a.files[i]).name if i >= 0 else ""
        if kind == "done" and payload:
            for p in payload:
                print(f"  ✓ {name} → {p}")
        elif kind in ("error", "skip"):
            print(f"  ✗ {name}: {payload}")
        elif kind == "combined":
            print(f"  ✓ combined → {payload}")

    results, _ = run_batch(a.files, a.to, opts, a.out, on_event=ev)
    return 1 if any(r.error for r in results) else 0


if __name__ == "__main__":
    sys.exit(_main())
