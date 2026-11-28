"""
Durable Cloud Storage State Sync & Multi-Screenshot OCR Engine for DhanyaQuant UP.

1. Persists live user-ingested WhatsApp dispatches and Godown inventory stacks to
   Google Cloud Storage (`gs://paddysage-basmati-state/live_state.json` by default on Cloud Run)
   using 100% Python stdlib + GCE/Cloud Run metadata OAuth2 tokens (zero external dependencies,
   zero secrets in repo). Automatically replays state on container cold-start or redeployment.
2. Extracts text from one or more WhatsApp screenshots (PNG/JPG/WEBP) via:
   - Tier 1: Local `tesseract` CLI (pre-installed in production `Dockerfile`)
   - Tier 2: macOS `Vision` framework via `/usr/bin/swift` (for local Mac development)
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from .live_sources import build_ssl_context

DEFAULT_GCS_BUCKET = "paddysage-basmati-state"
GCS_OBJECT_NAME = "live_state.json"

_TOKEN_LOCK = threading.Lock()
_CACHED_TOKEN: Optional[str] = None
_CACHED_TOKEN_EXP: float = 0.0
_REDACT_PHONE_RE = re.compile(r"\+?\d{1,3}[\s\-]?\d{4,5}[\s\-]?\d{4,6}|\(\d{5}[\s\-]?\d{5}\)")


def redact_sensitive_numbers(text: str) -> str:
    return _REDACT_PHONE_RE.sub("[REDACTED]", text or "")


def get_active_gcs_bucket(db_path: str, canonical_db_path: str) -> str:
    """
    Enable GCS state sync ONLY for the canonical production DB_PATH (never ephemeral unit-test DBs)
    when GCS_STATE_BUCKET is explicitly set OR when running inside Google Cloud Run (K_SERVICE set).
    """
    if os.path.abspath(db_path) != os.path.abspath(canonical_db_path):
        return ""
    explicit = (os.environ.get("GCS_STATE_BUCKET") or "").strip()
    if explicit.lower() in ("none", "off", "0", "false"):
        return ""
    if explicit:
        return explicit
    if os.environ.get("K_SERVICE"):
        return DEFAULT_GCS_BUCKET
    return ""


def _get_gcp_access_token(timeout_sec: float = 2.0) -> Optional[str]:
    global _CACHED_TOKEN, _CACHED_TOKEN_EXP
    env_tok = (os.environ.get("GCP_ACCESS_TOKEN") or "").strip()
    if env_tok:
        return env_tok

    now = time.monotonic()
    with _TOKEN_LOCK:
        if _CACHED_TOKEN and now < _CACHED_TOKEN_EXP:
            return _CACHED_TOKEN

    req = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        tok = str(payload.get("access_token") or "").strip()
        exp = float(payload.get("expires_in") or 300.0)
        if tok:
            with _TOKEN_LOCK:
                _CACHED_TOKEN = tok
                _CACHED_TOKEN_EXP = time.monotonic() + max(30.0, exp - 60.0)
            return tok
    except Exception:
        return None
    return None


def download_gcs_state(bucket: str, object_name: str = GCS_OBJECT_NAME, timeout_sec: float = 4.0) -> Optional[Dict[str, Any]]:
    if not bucket:
        return None
    token = _get_gcp_access_token()
    if not token:
        return None
    quoted_obj = urllib.parse.quote(object_name, safe="")
    url = f"https://storage.googleapis.com/storage/v1/b/{bucket}/o/{quoted_obj}?alt=media"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    ctx = build_ssl_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
            raw = resp.read().decode("utf-8")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        return None
    except Exception:
        return None


def upload_gcs_state(bucket: str, state_payload: Dict[str, Any], object_name: str = GCS_OBJECT_NAME, timeout_sec: float = 5.0) -> bool:
    if not bucket:
        return False
    token = _get_gcp_access_token()
    if not token:
        return False
    quoted_obj = urllib.parse.quote(object_name, safe="")
    url = f"https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o?uploadType=media&name={quoted_obj}"
    body = json.dumps(state_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    ctx = build_ssl_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def decode_base64_image(data_uri_or_b64: str) -> bytes:
    s = (data_uri_or_b64 or "").strip()
    if "," in s and s.lower().startswith("data:image/"):
        s = s.split(",", 1)[1]
    raw = base64.b64decode(s, validate=False)
    if len(raw) < 32:
        raise ValueError("Uploaded image is empty or corrupted")
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("Individual screenshot exceeds 8 MB limit")
    return raw


def _preprocess_for_ocr(img_path: str) -> str:
    """
    Upscale narrow stitched WhatsApp thumbnails (e.g. 280-600px wide) to >=1050px width
    with grayscale autocontrast + sharpening so Tesseract reads 6-8px green digits accurately.
    """
    try:
        from PIL import Image, ImageFilter, ImageOps  # type: ignore

        with Image.open(img_path) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            scale = 1
            if w < 420:
                scale = 3
            elif w < 850:
                scale = 2
            if scale > 1:
                resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
                rgb = rgb.resize((w * scale, h * scale), resample)
            gray = ImageOps.autocontrast(rgb.convert("L"), cutoff=1)
            sharp = gray.filter(ImageFilter.SHARPEN)
            out_path = img_path + ".prep.png"
            sharp.save(out_path, format="PNG")
            return out_path
    except Exception:
        return img_path


def _ocr_single_file_tesseract(img_path: str) -> str:
    tess_bin = shutil.which("tesseract")
    if not tess_bin:
        raise RuntimeError("tesseract not installed")
    prep_path = _preprocess_for_ocr(img_path)
    proc = subprocess.run(
        [tess_bin, prep_path, "stdout", "--oem", "1", "--psm", "6"],
        capture_output=True,
        text=True,
        timeout=25.0,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"tesseract exited with {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout


_MACOS_VISION_SWIFT = r"""
import Foundation
import Vision
import AppKit

let args = CommandLine.arguments.dropFirst()
for path in args {
    guard let img = NSImage(contentsOfFile: path),
          let cgImg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        continue
    }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = false
    let handler = VNImageRequestHandler(cgImage: cgImg, options: [:])
    try? handler.perform([req])
    let lines = (req.results ?? []).compactMap { $0.topCandidates(1).first?.string }
    print(lines.joined(separator: "\n"))
    print("\n")
}
"""


def ocr_whatsapp_images(image_bytes_list: List[bytes]) -> str:
    """
    Run high-accuracy OCR across 1..10 WhatsApp market screenshots and return combined plain text.
    """
    if not image_bytes_list:
        raise ValueError("No screenshot images provided")
    if len(image_bytes_list) > 10:
        raise ValueError("Maximum 10 screenshots allowed per batch")

    with tempfile.TemporaryDirectory(prefix="paddy_ocr_") as tmpdir:
        paths: List[str] = []
        for idx, raw in enumerate(image_bytes_list):
            ext = ".png"
            if raw[:3] == b"\xff\xd8\xff":
                ext = ".jpg"
            elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
                ext = ".webp"
            p = os.path.join(tmpdir, f"shot_{idx:02d}{ext}")
            with open(p, "wb") as f:
                f.write(raw)
            paths.append(p)

        if shutil.which("tesseract"):
            parts = [_ocr_single_file_tesseract(p) for p in paths]
            return "\n\n".join(pt.strip() for pt in parts if pt.strip())

        swift_bin = shutil.which("swift")
        if swift_bin:
            script_p = os.path.join(tmpdir, "ocr.swift")
            mod_cache = os.path.join(tmpdir, "swift_mod_cache")
            os.makedirs(mod_cache, exist_ok=True)
            with open(script_p, "w", encoding="utf-8") as sf:
                sf.write(_MACOS_VISION_SWIFT)
            proc = subprocess.run(
                [swift_bin, "-module-cache-path", mod_cache, script_p, *paths],
                capture_output=True,
                text=True,
                timeout=45.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()

        raise RuntimeError("No OCR engine (tesseract or macOS Vision) available on host")
