#!/usr/bin/env python3
"""
opencode_video_gen.py
=====================

A robust, fixed re-implementation of `video_gen.py`.

What it does (unchanged intent)
-------------------------------
Batch-generate AI videos through OpenRouter's video API.

  * Reads settings from `config.json` (see `CONFIG_FILE`), with the same keys as
    the original: `model`, `output_dir`, `default_duration`, optional
    `default_first_frame`, and a `scenes` list. Each scene has `file`, optional
    `duration`, optional `first_frame`.
  * For each scene: read a text prompt, optionally attach a local reference
    image as a base64 data URL `first_frame`, `POST /videos`, poll
    `polling_url` until `completed`, download the first `urls`/`unsigned_urls`
    entry, save `output_dir/<scene-name>_<timestamp><ext>`.
  * Writes an FFmpeg concat list `output_dir/videos.txt`. It does NOT run
    FFmpeg. Run it yourself from inside `output_dir`:

        ffmpeg -f concat -safe 0 -i videos.txt -c copy final_video.mp4

API key: `OPENROUTER_API_KEY` env var. Requires `requests`. Python 3.10+.

Bug fixes / recommendations applied (see `opencode_analysis` for the full list)
-----------------------------------------------------------------------------
 1. scene-name keeps directory -> output in missing subdir / escapes output_dir;
    concat breaks. FIXED: scene name = safe basename; `os.makedirs`;
    output always directly in `output_dir`. [bug #1]
 2. "All scenes complete!" printed inside loop. FIXED: printed once at end. [#2]
 3. `duration` not validated. FIXED: coerce int, require > 0, safe fallback. [#3]
 4. No `timeout=` on any HTTP call. FIXED: `REQUEST_TIMEOUT=(connect, read)`. [#4]
 5. Polling `while True` with no end / unknown status. FIXED: `MAX_POLL_ATTEMPTS`,
    `POLL_TIMEOUT_SECONDS`, explicit terminal sets, missing/unknown status
    handled, bounded. [#5]
 6. No `try/except`, no retry, no `try/finally`. FIXED: `_request_with_retry`
    (429/5xx + connection/timeout, exponential backoff, honors `Retry-After`);
    per-scene isolation; continue on error; partial progress not lost. [#6]
 7. Partial progress lost / `videos.txt` not written on failure. FIXED: collect
    successes, `try/finally`, write `videos.txt` from partial results, then
    report failures + non-zero exit. [#7]
 8. Missing `OPENROUTER_API_KEY` -> raw `KeyError`. FIXED: clear `SystemExit`. [#8]
 9. Everything relative to CWD. FIXED: anchor to `BASE_DIR` (`__file__`);
    absolute paths respected; output resolved under `output_dir`. [#9]
10. Reference-image MIME guessed crudely. FIXED: real type table + magic-byte
    sniff; reject unsupported instead of mislabeling as JPEG. [#10]
11. Output `.mp4` hard-coded. FIXED: infer extension from `Content-Type`/URL,
    `.mp4` fallback. [#11]
12. No checks on job response. FIXED: validate `id` + `polling_url`; clear
    errors; `result` JSON guarded; `video_url` absence still raised. [#12]
13. Empty / unreadable inputs not rejected. FIXED: require scene `file`; file
    exists; non-empty prompt; `first_frame` exists; `utf-8-sig`. [#13]
14. Concat list details. FIXED: `encoding="utf-8"`; `newline=""`; safe quoting;
    sanitized filenames; `os.path.basename`; collision-avoiding timestamp +
    unique-path; no list-of-nothing issue (empty list written honestly). [#14]
15. Whole-image read / whole-video memory. FIXED: stream download in chunks to a
    temp `.part` then `os.replace`; no `.content`. [#15]
16. API key sent to `video_url` host. FIXED: `Authorization` sent ONLY to
    trusted OpenRouter hosts; never leaked to third-party/CDN/pre-signed URLs;
    download without auth first. [#16]  (Security)
17. Leftover commented-out `failed` check. REMOVED. [#17]
18. Commented-out no-auth download. REMOVED. [#18]
19. `print` raw `duration`. FIXED: print validated duration. [#19]
20. Sleep 10s before first poll. FIXED: check first, sleep between attempts. [#20]
21. Sequential only. IMPROVED: optional `max_concurrency` (default `1` =
    original sequential); results reordered back to scene order for concat. [#21]
22. `requests` not pinned / hard-coded interval. NOTE: `POLL_INTERVAL_SECONDS`
    constant; pin `requests` in a requirements file for production. [#22]

Not-a-bug behaviors preserved
-----------------------------
  * `scene.get("first_frame", DEFAULT_FIRST_FRAME)`: default only when key
    ABSENT; per-scene `null`/`""` DISABLES the reference image for that scene.
  * `scene.get("duration", DEFAULT_DURATION)` semantic kept, then validated.
  * `os.makedirs(output_dir, exist_ok=True)`.
  * Original API contract: `POST /videos`, `model/prompt/duration`,
    `frame_images=[{type:image_url,frame_type:first_frame,image_url:{url}}]`,
    `polling_url`, `status` `completed/failed/cancelled/expired`, `urls` /
    `unsigned_urls`, base64 data URLs, `output_dir/videos.txt` `file 'name'`.
  * No changes to `video_gen.py`. Original not modified.

Caveats (honest)
----------------
  * I did NOT call the live OpenRouter API. Exact server schema / status strings
    / whether `urls` are pre-signed / whether non-`.mp4` outputs occur are taken
    from the original script + README; not re-verified online. Inference (#10
    image types, #11 video ext, #16 auth-on-download) uses safe fallbacks.
  * `requests` must be installed; version not pinned inside this script.
"""

from __future__ import annotations

import base64
import json
import math
import mimetypes
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urlparse

import requests

# ==========================================================
# CONFIG / CONSTANTS
# ==========================================================

CONFIG_FILE = "config.json"
API = "https://openrouter.ai/api/v1"
API_KEY_ENV = "OPENROUTER_API_KEY"

# Paths are anchored to this script's directory, NOT the current working dir. [#9]
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# HTTP robustness. [#4 #6 #22]
REQUEST_TIMEOUT = (10, 60)            # (connect_timeout, read_timeout) seconds
MAX_RETRIES = 3                       # retries after the first attempt
RETRY_BACKOFF_SECONDS = 1.0           # base for exponential backoff
RETRY_BACKOFF_MAX_SECONDS = 30.0
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
DOWNLOAD_CHUNK_SIZE = 1024 * 64       # 64 KiB streaming chunks [#15]

# Polling. [#5 #20 #22]
POLL_INTERVAL_SECONDS = 10
MAX_POLL_ATTEMPTS = 120               # hard cap on number of polls
POLL_TIMEOUT_SECONDS = 60 * 60        # overall deadline per scene (seconds)
TERMINAL_OK = {"completed"}
TERMINAL_FAIL = {"failed", "cancelled", "expired"}

# Concurrency. Default 1 == original sequential. [#21]
DEFAULT_MAX_CONCURRENCY = 1

# Timestamp for output names. Microseconds + uniqueness check -> no collisions. [#14]
TIMESTAMP_FORMAT = "%Y%m%d_%H%M%S_%f"

# Safe filename characters for scene names. [#1 #14]
_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9._-]+")

# Reference-image MIME table. [#10]
_IMAGE_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".svg": "image/svg+xml",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".avif": "image/avif",
}

# Video container extensions we accept when inferring output extension. [#11]
_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v", ".mpeg", ".mpg", ".ogv"}


# ==========================================================
# SMALL UTILITIES
# ==========================================================

def _eprint(*args: Any, **kwargs: Any) -> None:
    kwargs.setdefault("file", sys.stderr)
    print(*args, **kwargs)


def _resolve_input_path(path: str) -> str:
    """Resolve a config-relative path against BASE_DIR; absolute paths win. [#9]"""
    if os.path.isabs(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(BASE_DIR, path))


def _safe_scene_name(scene_file: str) -> str:
    """Sanitized, directory-free scene name for output filenames. [#1 #14]"""
    stem = os.path.splitext(os.path.basename(scene_file))[0]
    cleaned = _UNSAFE_NAME_CHARS.sub("_", stem).strip("._-")
    return cleaned or "scene"


def _unique_path(path: str) -> str:
    """Avoid overwriting: append -1, -2, ... if path already exists. [#14]"""
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(f"{root}_{i}{ext}"):
        i += 1
    return f"{root}_{i}{ext}"


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _sleep_backoff(attempt: int, retry_after: Optional[str] = None) -> None:
    """Exponential backoff; honor numeric Retry-After if present. [#6]"""
    delay = RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
    if retry_after:
        try:
            delay = max(delay, float(retry_after))
        except (TypeError, ValueError):
            pass
    time.sleep(min(delay, RETRY_BACKOFF_MAX_SECONDS))


# ==========================================================
# VALIDATION / CONFIG LOADING
# ==========================================================

def _validate_duration(value: Any, *, field: str) -> int:
    """Coerce to int seconds, reject bools/non-numbers, require > 0. [#3]"""
    if isinstance(value, bool):
        raise ValueError(f"{field}: boolean is not a valid duration: {value!r}")
    if isinstance(value, (int, float)):
        num = value
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            raise ValueError(f"{field}: empty duration string")
        try:
            num = int(s)
        except ValueError:
            try:
                num = float(s)
            except ValueError:
                raise ValueError(f"{field}: not a number: {value!r}") from None
    else:
        raise ValueError(f"{field}: invalid duration type: {value!r}")
    if isinstance(num, float) and not math.isfinite(num):  # reject NaN / inf. [#3]
        raise ValueError(f"{field}: duration must be finite, got {num!r}")
    if num <= 0:
        raise ValueError(f"{field}: duration must be > 0, got {num!r}")
    # Duration in seconds; require whole seconds (reject 5.5 -> don't silently floor).
    if int(num) != num:
        raise ValueError(f"{field}: duration must be a whole number of seconds, got {num!r}")
    return int(num)


def _load_config() -> dict[str, Any]:
    """Load + validate config.json (relative to BASE_DIR). [#8 #9 #12]"""
    config_path = os.path.join(BASE_DIR, CONFIG_FILE)
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
    except FileNotFoundError:
        raise SystemExit(f"ERROR: config file not found: {config_path}") from None
    except json.JSONDecodeError as exc:
        raise SystemExit(f"ERROR: invalid JSON in {config_path}: {exc}") from None

    if not isinstance(config, dict):
        raise SystemExit(f"ERROR: {config_path} must contain a JSON object")

    for key in ("model", "output_dir", "default_duration", "scenes"):
        if key not in config:
            raise SystemExit(f"ERROR: config missing required key: {key!r}")

    if not isinstance(config["scenes"], list):
        raise SystemExit("ERROR: config 'scenes' must be a list")

    # Validate default duration once. [#3]
    try:
        config["default_duration"] = _validate_duration(
            config["default_duration"], field="default_duration"
        )
    except ValueError as exc:
        raise SystemExit(f"ERROR: {exc}") from None

    return config


def _load_api_key() -> str:
    """Read OPENROUTER_API_KEY; clear message instead of raw KeyError. [#8] Never print it."""
    key = os.environ.get(API_KEY_ENV)
    if not key or not key.strip():
        raise SystemExit(
            f"ERROR: {API_KEY_ENV} environment variable is not set.\n"
            f'Set it, e.g.: export {API_KEY_ENV}="your_api_key_here"'
        )
    return key.strip()


# ==========================================================
# HTTP WITH RETRY / TIMEOUT [#4 #6 #12]
# ==========================================================

def _request_with_retry(
    method: str,
    url: str,
    *,
    headers: Optional[dict[str, str]] = None,
    json_body: Optional[dict[str, Any]] = None,
    timeout: tuple[float, float] = REQUEST_TIMEOUT,
    max_retries: int = MAX_RETRIES,
) -> requests.Response:
    """
    requests with timeout + retry on connection/timeout + 429/5xx (exp backoff).
    Returns the final Response (caller still checks status). [#4 #6]
    """
    attempt = 0
    while True:
        try:
            resp = requests.request(
                method,
                url,
                headers=headers,
                json=json_body,
                timeout=timeout,
            )
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
            attempt += 1
            if attempt > max_retries:
                raise
            _eprint(
                f"Transient {type(exc).__name__} on {method} {url}; "
                f"retry {attempt}/{max_retries}..."
            )
            _sleep_backoff(attempt)
            continue

        if resp.status_code in RETRYABLE_STATUS:
            attempt += 1
            if attempt > max_retries:
                return resp  # let caller raise_for_status
            _eprint(
                f"HTTP {resp.status_code} on {method} {url}; "
                f"retry {attempt}/{max_retries}..."
            )
            _sleep_backoff(attempt, resp.headers.get("Retry-After"))
            continue

        return resp


# ==========================================================
# REFERENCE IMAGE HELPERS [#10 #13]
# ==========================================================

def _sniff_image_mime(data: bytes) -> Optional[str]:
    """Detect image type from magic bytes when extension is unknown. [#10]"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    # SVG (XML); crude check.
    head = data.lstrip()[:512].lower()
    if head.startswith(b"<?xml") or head.startswith(b"<svg"):
        return "image/svg+xml"
    return None


def _image_mime(path: str, data: bytes) -> str:
    """Real MIME; reject unsupported instead of mislabeling as JPEG. [#10]"""
    ext = os.path.splitext(path)[1].lower()
    if ext in _IMAGE_MIME_BY_EXT:
        return _IMAGE_MIME_BY_EXT[ext]
    guessed = mimetypes.guess_type(path)[0]
    if guessed and guessed.startswith("image/"):
        return guessed
    sniffed = _sniff_image_mime(data)
    if sniffed:
        return sniffed
    raise ValueError(f"Unsupported/unknown reference image type: {path!r}")


def image_to_data_url(path: str) -> str:
    """Read a local image -> base64 data URL. Original helper, hardened. [#10 #13]"""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Reference image not found: {path}")
    with open(path, "rb") as f:
        data = f.read()
    if not data:
        raise ValueError(f"Reference image is empty: {path}")
    mime = _image_mime(path, data)
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


# ==========================================================
# SCENE INPUT RESOLUTION [#3 #9 #13]
# ==========================================================

def _resolve_scene_file(scene: dict[str, Any], base_dir: str) -> str:
    if not isinstance(scene, dict):
        raise ValueError(f"Scene must be an object, got: {scene!r}")
    raw = scene.get("file")
    if not raw or not isinstance(raw, str):
        raise ValueError(f"Scene missing required 'file' key: {scene!r}")
    path = raw if os.path.isabs(raw) else os.path.join(base_dir, raw)
    path = os.path.normpath(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Scene prompt file not found: {path}")
    return path


def _resolve_duration(scene: dict[str, Any], default: int) -> int:
    """Key absent -> default; explicit null -> default; then validate. [#3]"""
    if "duration" not in scene or scene.get("duration") is None:
        return default
    return _validate_duration(scene.get("duration"), field="duration")


def _resolve_first_frame(scene: dict[str, Any], default: Optional[str], base_dir: str) -> Optional[str]:
    """
    Key absent -> default; per-scene null/"" DISABLES image (not-bug preserved).
    Non-empty value must point to an existing file. [#9 #13]
    """
    if "first_frame" in scene:
        raw = scene["first_frame"]
    else:
        raw = default

    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ValueError(f"first_frame must be a string path or null, got: {raw!r}")

    path = raw if os.path.isabs(raw) else os.path.join(base_dir, raw)
    path = os.path.normpath(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"first_frame image not found: {path}")
    return path


# ==========================================================
# OPENROUTER VIDEO API [#12 #5]
# ==========================================================

def _build_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def _submit_video_job(payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    """POST /videos; validate job response. [#12 #4 #6]"""
    resp = _request_with_retry(
        "POST",
        f"{API}/videos",
        headers=headers,
        json_body=payload,
    )
    print("Submission Status:", resp.status_code)
    if not resp.ok:
        # Server response (not secrets). [#honesty]
        _eprint(resp.text)
        resp.raise_for_status()

    try:
        job = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"Submission returned non-JSON body: {resp.text!r}") from exc

    if not isinstance(job, dict):
        raise RuntimeError(f"Unexpected submission response type: {job!r}")

    # [#12] validate required fields instead of raw KeyError.
    video_id = job.get("id")
    polling_url = job.get("polling_url")
    if not video_id:
        raise RuntimeError(f"Submission response missing 'id':\n{job}")
    if not polling_url:
        raise RuntimeError(f"Submission response missing 'polling_url':\n{job}")

    return job


def _wait_for_completion(polling_url: str, headers: dict[str, str]) -> dict[str, Any]:
    """
    Poll until completed; raise on failed/cancelled/expired; bounded. [#5 #6 #20]
    No leading sleep; sleep only between attempts. Unknown/missing status ->
    keep polling but bounded. Transient 429/5xx retried by _request_with_retry.
    """
    attempts = 0
    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS

    while True:
        resp = _request_with_retry("GET", polling_url, headers=headers)
        resp.raise_for_status()

        try:
            result = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"Poll returned non-JSON body: {resp.text!r}") from exc

        if not isinstance(result, dict):
            raise RuntimeError(f"Unexpected poll response type: {result!r}")

        raw_status = result.get("status")
        status = raw_status.strip().lower() if isinstance(raw_status, str) else None

        print("Status:", raw_status if raw_status is not None else "<missing>")

        if status in TERMINAL_OK:
            return result

        if status in TERMINAL_FAIL:
            raise RuntimeError(f"Generation failed:\n{result}")

        if status is None:
            _eprint("Warning: missing 'status' in poll response; continuing (bounded).")
        elif status not in TERMINAL_OK and status not in TERMINAL_FAIL:
            # Unknown status handled explicitly, not treated as completion. [#5]
            _eprint(f"Warning: unknown status {raw_status!r}; continuing (bounded).")

        attempts += 1
        if attempts >= MAX_POLL_ATTEMPTS:
            raise TimeoutError(
                f"Polling exceeded MAX_POLL_ATTEMPTS={MAX_POLL_ATTEMPTS}; last={result}"
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Polling exceeded {POLL_TIMEOUT_SECONDS}s deadline; last={result}"
            )

        time.sleep(POLL_INTERVAL_SECONDS)


def _pick_video_url(result: dict[str, Any]) -> str:
    """First non-empty string in `urls`, else `unsigned_urls`. [#12]"""
    for key in ("urls", "unsigned_urls"):
        value = result.get(key)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str) and item.strip():
                    return item.strip()
    raise RuntimeError(f"No video URL found:\n{result}")


def _guess_video_extension(video_url: str, content_type: Optional[str]) -> str:
    """Infer output container; `.mp4` fallback. [#11]"""
    if content_type:
        mime = content_type.split(";")[0].strip().lower()
        if mime.startswith("video/"):
            ext = mimetypes.guess_extension(mime)
            if ext and ext.lower() in _VIDEO_EXTS:
                return ext.lower()
    suffix = os.path.splitext(urlparse(video_url).path)[1].lower()
    if suffix in _VIDEO_EXTS:
        return suffix
    return ".mp4"


# ==========================================================
# DOWNLOAD [#15 #16 #4 #6 #11]
# ==========================================================

def _download_auth_headers(video_url: str, api_key: str) -> dict[str, str]:
    """
    Send Authorization ONLY to trusted OpenRouter hosts; never leak key to a
    third-party/CDN/pre-signed `video_url`. [#16]
    """
    host = urlparse(video_url).netloc.lower()
    api_host = urlparse(API).netloc.lower()
    if host == api_host or host.endswith("." + api_host):
        return {"Authorization": f"Bearer {api_key}"}
    return {}


def _download_video(
    video_url: str,
    output_dir: str,
    filename_stem: str,
    api_key: str,
) -> str:
    """
    Stream to a temp `.part`, then atomic os.replace; no whole-video `.content`.
    Retry transient connect/timeout + 429/5xx. Infer extension. [#15 #11 #16 #4 #6 #1]
    """
    headers = _download_auth_headers(video_url, api_key)  # NOT the OpenRouter HEADERS. [#16]

    last_exc: Optional[BaseException] = None
    for attempt in range(MAX_RETRIES + 1):
        resp: Optional[requests.Response] = None
        try:
            resp = requests.get(
                video_url,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
                stream=True,  # [#15]
            )
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
            last_exc = exc
            if attempt < MAX_RETRIES:
                _eprint(f"Transient {type(exc).__name__} on download; retry {attempt + 1}/{MAX_RETRIES}...")
                _sleep_backoff(attempt + 1)
                continue
            raise

        if resp.status_code in RETRYABLE_STATUS:
            last_exc = RuntimeError(f"HTTP {resp.status_code} on download")
            resp.close()
            if attempt < MAX_RETRIES:
                _eprint(f"HTTP {resp.status_code} on download; retry {attempt + 1}/{MAX_RETRIES}...")
                _sleep_backoff(attempt + 1, resp.headers.get("Retry-After"))
                continue
            resp.raise_for_status()

        if not resp.ok:
            resp.raise_for_status()  # no retry for non-transient 4xx. [#6]

        ext = _guess_video_extension(video_url, resp.headers.get("Content-Type"))  # [#11]

        os.makedirs(output_dir, exist_ok=True)  # [#1 #9]
        video_path = _unique_path(os.path.join(output_dir, f"{filename_stem}{ext}"))  # [#1 #14]
        part_path = video_path + ".part"

        try:
            with open(part_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):  # [#15]
                    if chunk:
                        f.write(chunk)
            os.replace(part_path, video_path)  # atomic. [#15]
        except Exception:
            _remove_quietly(part_path)
            raise
        finally:
            resp.close()

        return video_path

    raise RuntimeError(f"Download failed after retries: {video_url}") from last_exc


# ==========================================================
# COST REPORTING (per scene + total) [#honesty]
# ==========================================================
#
# NOTE: We do NOT invent prices. We only surface what OpenRouter actually
# returns. If no cost field is present in the response, cost is reported as
# "unknown". Pricing for the chosen `model` (e.g. `tbc/mischief-1`,
# `heygen/heygen-video-1`) is NOT verifiable offline; check OpenRouter's
# pricing for the exact model. We do not claim Gemini costs more or less.

# Candidate keys (checked case-insensitively in nested dicts/lists).
_COST_KEYS = (
    "cost", "cost_usd", "costUsd", "cost_usd_cents", "total_cost", "totalCost",
    "total_cost_usd", "totalCostUsd", "total_usd", "totalUsd", "usd",
    "amount_usd", "amountUsd", "price", "price_usd", "priceUsd",
    "charged_amount", "chargedAmount", "spend", "spent",
)
# `*_cents` are converted to dollars (divided by 100) when numeric.
_CENTS_KEYS = {"cost_usd_cents", "costUsdCents"}
_NEST_KEYS = ("usage", "pricing", "cost", "costs", "cost_breakdown", "costBreakdown",
              "billing", "meta", "data", "result", "usage_details", "usageDetails")


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().lstrip("$"))
        except ValueError:
            return None
    return None


def _extract_cost(obj: Any, *, _depth: int = 0) -> Optional[float]:
    """
    Best-effort extraction of a reported USD cost from an OpenRouter response.
    Returns None if nothing recognizable is present. Does NOT compute pricing.
    """
    if _depth > 4 or obj is None:
        return None

    if isinstance(obj, list):
        total = 0.0
        found = False
        for item in obj:
            c = _extract_cost(item, _depth=_depth + 1)
            if c is not None:
                total += c
                found = True
        return total if found else None

    if not isinstance(obj, dict):
        return None

    # Build case-insensitive view.
    lower = {str(k).lower(): v for k, v in obj.items()}

    for key in _COST_KEYS:
        lk = key.lower()
        if lk in lower:
            num = _as_float(lower[lk])
            if num is not None:
                return num / 100.0 if key in _CENTS_KEYS else num

    for nest in _NEST_KEYS:
        if nest in lower:
            c = _extract_cost(lower[nest], _depth=_depth + 1)
            if c is not None:
                return c

    # Fallback: scan any remaining values (nested dicts/lists). [#honesty]
    for key, value in lower.items():
        if isinstance(value, (dict, list)):
            c = _extract_cost(value, _depth=_depth + 1)
            if c is not None:
                return c

    return None


def _format_cost(cost: Optional[float]) -> str:
    if cost is None:
        return "unknown (not reported by OpenRouter)"
    return f"${cost:.4f}"


# ==========================================================
# PER-SCENE PROCESSING [#6 #7 #1 #13]
# ==========================================================

def _process_scene(
    scene: dict[str, Any],
    *,
    index: int,
    model: str,
    default_duration: int,
    default_first_frame: Optional[str],
    output_dir: str,
    headers: dict[str, str],
    api_key: str,
    base_dir: str,
) -> dict[str, Any]:
    """Process one scene; returns {video_path, cost}. Raises on failure (caught by _process_scene_safe)."""
    scene_file = _resolve_scene_file(scene, base_dir)  # [#13 #9]

    duration = _resolve_duration(scene, default_duration)  # [#3]
    first_frame = _resolve_first_frame(scene, default_first_frame, base_dir)  # [#9 #13]

    with open(scene_file, "r", encoding="utf-8-sig") as f:  # [#13 utf-8-sig]
        prompt = f.read().strip()
    if not prompt:
        raise ValueError(f"Scene prompt file is empty: {scene_file}")  # [#13]

    # `scene_name` safe basename; never retains directory. [#1 #14]
    scene_name = _safe_scene_name(scene.get("file") or scene_file)
    original_scene_label = scene.get("file", scene_file)

    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "duration": duration,  # validated. [#3]
    }

    if first_frame:
        print(f"Using reference image: {first_frame}")
        payload["frame_images"] = [
            {
                "type": "image_url",
                "frame_type": "first_frame",
                "image_url": {"url": image_to_data_url(first_frame)},
            }
        ]

    print("\n" + "=" * 60)
    print(f"Processing: {original_scene_label}")
    print(f"Duration: {duration}s")  # validated value. [#19]
    print("=" * 60)

    print("Submitting video job...")
    job = _submit_video_job(payload, headers)  # [#12 #4 #6]

    video_id = job["id"]
    polling_url = job["polling_url"]

    print("Video ID:", video_id)
    print("Poll URL:", polling_url)
    print("Reference image:", first_frame or "none")

    print("Waiting for completion...")
    result = _wait_for_completion(polling_url, headers)  # [#5 #6 #20]

    # Per-scene cost: only what OpenRouter reports; unknown if absent. [#honesty]
    scene_cost = _extract_cost(result)

    video_url = _pick_video_url(result)  # [#12]

    timestamp = datetime.now().strftime(TIMESTAMP_FORMAT)  # [#14]
    filename_stem = f"{scene_name}_{timestamp}"

    print("Downloading video...")
    video_path = _download_video(video_url, output_dir, filename_stem, api_key)  # [#15 #16 #11 #1]
    print(f"Saved video: {video_path}")
    print(f"Scene cost: {_format_cost(scene_cost)}")

    return {"video_path": video_path, "cost": scene_cost}


def _process_scene_safe(
    scene: dict[str, Any],
    index: int,
    **kwargs: Any,
) -> dict[str, Any]:
    """Per-scene isolation: never raise; report success/failure. [#6 #7]"""
    try:
        scene_result = _process_scene(scene, index=index, **kwargs)
        return {
            "index": index,
            "ok": True,
            "video_path": scene_result["video_path"],
            "cost": scene_result.get("cost"),  # None => unknown. [#honesty]
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 - intentionally isolate per-scene failure. [#6 #7]
        label = scene.get("file") if isinstance(scene, dict) else scene
        _eprint(f"ERROR: scene {index + 1} ({label!r}) failed: {type(exc).__name__}: {exc}")
        return {"index": index, "ok": False, "video_path": None, "cost": None, "error": f"{type(exc).__name__}: {exc}"}


# ==========================================================
# CONCAT LIST [#14]
# ==========================================================

def _ffmpeg_concat_quote(name: str) -> str:
    """Escape a single quote for ffmpeg concat `file '...'`. [#14]"""
    return "'" + name.replace("'", "'\\''") + "'"


def write_concat_list(concat_path: str, videos: list[str]) -> None:
    """
    `file '<basename>'`, UTF-8, no newline translation; order = scene order;
    run ffmpeg from inside output_dir with `-safe 0`. [#14]  Filenames are
    sanitized upstream so quoting is belt-and-suspenders.
    """
    with open(concat_path, "w", encoding="utf-8", newline="") as f:
        for video in videos:
            f.write(f"file {_ffmpeg_concat_quote(os.path.basename(video))}\n")


# ==========================================================
# MAIN [#2 #7 #9 #21]
# ==========================================================

def main() -> None:
    api_key = _load_api_key()                 # [#8]
    headers = _build_headers(api_key)

    print(f"Loading {os.path.join(BASE_DIR, CONFIG_FILE)}")
    config = _load_config()                   # [#8 #9]
    print("Config loaded successfully")

    model = config["model"]
    if not isinstance(model, str) or not model.strip():
        raise SystemExit("ERROR: config 'model' must be a non-empty string")

    # Resolve output_dir under BASE_DIR; create it. [#9 #1]
    output_dir_cfg = config["output_dir"]
    output_dir = output_dir_cfg if os.path.isabs(output_dir_cfg) else os.path.join(BASE_DIR, output_dir_cfg)
    output_dir = os.path.normpath(output_dir)
    os.makedirs(output_dir, exist_ok=True)

    default_duration = config["default_duration"]              # validated. [#3]
    default_first_frame = config.get("default_first_frame")   # `.get`, may be None. [not-bug]
    scenes: list[Any] = config["scenes"]

    max_concurrency = int(config.get("max_concurrency", DEFAULT_MAX_CONCURRENCY) or 1)  # [#21]
    max_concurrency = max(1, max_concurrency)

    print(f"Output directory: {output_dir}")
    print(f"Scenes: {len(scenes)} | max_concurrency={max_concurrency}")

    common_kwargs: dict[str, Any] = dict(
        model=model.strip(),
        default_duration=default_duration,
        default_first_frame=default_first_frame,
        output_dir=output_dir,
        headers=headers,
        api_key=api_key,
        base_dir=BASE_DIR,
    )

    concat_file = os.path.join(output_dir, "videos.txt")

    n = len(scenes)
    results: list[Optional[dict[str, Any]]] = [None] * n

    # try/finally: always write concat list from partial successes. [#7]
    try:
        if max_concurrency <= 1 or n <= 1:
            # Original sequential behavior. [#21 default]
            for i, scene in enumerate(scenes):
                results[i] = _process_scene_safe(scene, i, **common_kwargs)
        else:
            with ThreadPoolExecutor(max_workers=max_concurrency) as executor:  # [#21]
                futures = {
                    executor.submit(_process_scene_safe, scene, i, **common_kwargs): i
                    for i, scene in enumerate(scenes)
                }
                for future in as_completed(futures):
                    i = futures[future]
                    results[i] = future.result()  # _process_scene_safe never raises. [#6 #7]
    finally:
        # Scene order = original order; only successes. [#7 #14 #21]
        generated_videos = [
            results[i]["video_path"]
            for i in range(n)
            if results[i] and results[i].get("ok") and results[i].get("video_path")
        ]
        write_concat_list(concat_file, generated_videos)  # [#14]
        print(f"Created concat list: {concat_file}")

    succeeded = sum(1 for r in results if r and r.get("ok"))
    failed = [r for r in results if r and not r.get("ok")]

    # ---- Cost summary (only what OpenRouter reports; unknown if absent). ---- [#honesty]
    known_costs = [
        r["cost"] for r in results
        if r and r.get("ok")
        and isinstance(r.get("cost"), (int, float)) and not isinstance(r.get("cost"), bool)
    ]
    total_cost = sum(known_costs)
    unknown_cost_count = succeeded - len(known_costs)

    print("\n" + "=" * 60)
    print(f"Done. {succeeded}/{n} scene(s) succeeded, {len(failed)} failed.")
    if known_costs:
        suffix = f" (+{unknown_cost_count} scene(s) unknown)" if unknown_cost_count else ""
        print(f"Total cost: ${total_cost:.4f}{suffix}")
    else:
        print("Total cost: unknown (no cost reported by OpenRouter for any scene)")
    print(f"Concat list: {concat_file}")
    print("=" * 60)

    if failed:
        _eprint(f"ERROR: {len(failed)} scene(s) failed. Partial results are still in {concat_file}.")  # [#7]
        for r in failed:
            _eprint(f"  - scene {r['index'] + 1}: {r['error']}")
        raise SystemExit(1)  # non-zero on any failure. [#7]

    print("\nAll scenes complete!")  # printed ONCE at end. [#2]


if __name__ == "__main__":
    main()
