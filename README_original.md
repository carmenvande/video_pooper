# video_pooper

**Batch AI video generator for [OpenRouter](https://openrouter.ai)'s video API.**

`video_gen_v1.py` reads a list of scenes from `config.json`, submits one text-to-video job per scene (optionally with a reference **first-frame** image), polls each job to completion, downloads the resulting videos, and writes an FFmpeg concat list so you can stitch everything into a single `final_video.mp4`. It does **not** run FFmpeg for you.

Per its own module docstring, this is a robust, hardened re-implementation of an earlier `video_gen.py` (the original is not modified): input validation, HTTP timeouts + retries with backoff, bounded polling, per-scene error isolation, safe collision-free filenames, streamed atomic downloads, no API-key leakage, partial-progress preservation, and honest cost reporting. (The docstring references an `opencode_analysis` write-up and a `video_gen.py` original; neither is part of this repo.)

---

## Features

- **Batch scenes** — one entry per scene in `config.json`; each prompt read from a UTF-8 text file.
- **Reference first frame** — optional per-scene image attached as `frame_images[0]` with `type: "image_url"`, `frame_type: "first_frame"`, base64-encoded as a data URL; real MIME detection (extension table + `mimetypes` + magic-byte sniffing); per-scene override or disable; global `default_first_frame`.
- **Validated durations** — whole seconds, integer `> 0`, per-scene override, configurable default; booleans, NaN/±inf, non-numbers, non-whole seconds rejected; numeric strings coerced.
- **Bounded, retried polling** — `status` `completed` / `failed` / `cancelled` / `expired`; unknown or missing statuses are warned about but tolerated, always bounded; `MAX_POLL_ATTEMPTS` + `POLL_TIMEOUT_SECONDS`; first check immediate, sleep only between attempts.
- **Robust HTTP** — `(10s, 60s)` connect/read timeouts; `MAX_RETRIES=3`; exponential backoff (1s × 2ⁿ, cap 30s); numeric `Retry-After` honored; retry on connection/timeout and HTTP `429/500/502/503/504`; **no** retry for other 4xx; server error bodies surfaced (never secrets).
- **Streamed, atomic downloads** — 64 KiB chunks to a `.part` temp file then `os.replace`; `.part` removed on error; transient retry; output container inferred from `Content-Type` / URL with `.mp4` fallback (not hard-coded); safe unique filenames.
- **Per-scene isolation** — one scene failing doesn't stop the rest; partial results kept; **non-zero exit** if any scene failed.
- **Always-written concat list** — `videos.txt` in `output_dir`, original scene order, successes only, written even on partial failure or empty result (`try/finally`).
- **Optional concurrency** — `max_concurrency` (default `1` = original sequential); `ThreadPoolExecutor`; results reordered back to scene order for output.
- **Cost reporting** — per-scene + total, **only** values OpenRouter actually reports (`unknown` otherwise); best-effort key scan; **no invented pricing**; no claim that any model costs more or less.
- **No secret leakage** — API key from env only, never printed; `Authorization: Bearer` sent **only** to `openrouter.ai` (or its subdomains) for video downloads; never to third-party CDNs / pre-signed URLs. (The `polling_url` returned by the API is queried with the same `Authorization` header; see Security notes.)
- **Safe paths** — everything anchored to the **script's directory** (not the shell's CWD); absolute paths respected; outputs always directly inside `output_dir`; scene names sanitized (no directory escape); collision-avoiding timestamps; never overwrites.
- **Honest validation** — clear `SystemExit` messages instead of raw `KeyError` / `JSONDecodeError`; empty/unreadable inputs rejected; UTF-8 BOM (`utf-8-sig`) tolerated; `status` matching case-insensitive/trimmed.

---

## Requirements

- **Python 3.10+** (uses `from __future__ import annotations`, `dict[str, Any]`, `Optional`, `tuple[float, float]`, `list[...]`).
- [`requests`](https://pypi.org/project/requests/) — `pip install requests`. The script itself does **not** pin a version; **pin it in `requirements.txt` for production** (the script's own note says so).
- An **OpenRouter** account + API key.
- A **video-capable model slug** for `model`. This repo's `config.json` currently uses `heygen/heygen-video-1`; see OpenRouter's model list for what your account can actually use. Pricing for any model is **not** verified by this script.
- **FFmpeg** (optional; only needed to concatenate outputs afterwards; never invoked by the script).

---

## Setup

1. Put `video_gen_v1.py` at your repo root. It expects `config.json` **next to itself** (not next to your shell).
2. Install dependencies:
   ```sh
   pip install requests
   # or, recommended for production:
   pip install -r requirements.txt   # pin `requests==<version>`
   ```
3. Provide an API key (never commit it):
   ```sh
   export OPENROUTER_API_KEY="your_api_key_here"
   ```
   Windows PowerShell: `$env:OPENROUTER_API_KEY="your_api_key_here"`.
   Get a key from your OpenRouter account dashboard. If the variable is missing, blank, or whitespace-only, the script exits with a clear message (`ERROR: OPENROUTER_API_KEY environment variable is not set.`). Nothing in the repo stores the key.
4. Create `config.json` (see below).

Suggested `.gitignore`:

```
videos/
__pycache__/
.env
```

(Adjust `videos/` to match your `output_dir`. Keep keys out of the repo; prefer a secret manager / environment variable.)

---

## Configuration (`config.json`)

- Located at `<script-dir>/config.json`. **Must be a JSON object.** Invalid JSON, missing required keys, or wrong types cause a non-zero `SystemExit` with a clear message.
- **All relative paths are resolved against the script's directory**, not your current working directory. Absolute paths win. Applies to `output_dir`, scene `file`, `first_frame`, and `default_first_frame`.
- No CLI arguments; behavior is driven entirely by `config.json` + `OPENROUTER_API_KEY`. The script always reads `CONFIG_FILE = "config.json"` from `BASE_DIR` (the script's own directory).

### Required keys

| Key | Type | Description |
|---|---|---|
| `model` | non-empty string | OpenRouter model slug for video generation (`model.strip()`). |
| `output_dir` | string | Where videos + `videos.txt` are written. Relative → under script dir; absolute respected; created with `os.makedirs(output_dir, exist_ok=True)`. |
| `default_duration` | integer seconds `> 0` | Default clip length; validated once at load. |
| `scenes` | list | One object per scene (schema below). May be empty. |

### Optional keys

| Key | Type | Default | Description |
|---|---|---|---|
| `default_first_frame` | string path or `null` | `null` | Reference image used when a scene **omits** `first_frame`. A per-scene `first_frame` key present with `null` or `""` **disables** the image for that scene. Relative → script dir. Must point to an existing file. |
| `max_concurrency` | integer `≥ 1` | `1` | `1` = sequential (original behavior). `>1` = concurrent worker threads; output order still equals scene order. `0`/null/`""` → `1`; values clamped to `≥1`. |

### Scene object

Each scene **must be a JSON object** (`_resolve_scene_file` rejects non-dicts). Scene-level errors are collected per scene and don't abort other scenes.

| Key | Required | Type | Description |
|---|---|---|---|
| `file` | **yes** | non-empty string | Path to a **UTF-8 prompt file** (text, not inline prompt). Relative → script dir; absolute wins. Must exist (`os.path.isfile`); content stripped; must be non-empty; `utf-8-sig` BOM tolerated. |
| `duration` | no | integer seconds `> 0`, numeric string, or `null` | Override `default_duration`. Key **absent** → default. **`null` → default.** Rejects bool, NaN/±inf, non-numbers, non-whole seconds (e.g. `5.5`), `≤ 0`, empty string. `"5"` / `5.0` → `5`. |
| `first_frame` | no | string path or `null` | Reference image. Key **absent** → `default_first_frame`. **`null` or `""` → disabled** for this scene. Otherwise must be a string path to an existing image. Relative → script dir. |

### Duration validation (exact rules)

`_validate_duration`: reject `bool`; accept `int`/`float`; accept `str` (trimmed; `int(s)` then `float(s)`); require finite; require `> 0`; require whole seconds (`int(num) == num`, never silently floor); else `ValueError`. `default_duration` → `SystemExit`; per-scene → per-scene failure.

### Reference-image MIME handling

`image_to_data_url`: file must exist + be non-empty; read fully; base64 → `data:<mime>;base64,...`. `_image_mime` order: extension table → `mimetypes.guess_type` (must start `image/`) → `_sniff_image_mime` → else reject `Unsupported/unknown reference image type`.

- Extension table `_IMAGE_MIME_BY_EXT`: `.png`→`image/png`, `.jpg`/`.jpeg`→`image/jpeg`, `.webp`→`image/webp`, `.gif`→`image/gif`, `.bmp`→`image/bmp`, `.tif`/`.tiff`→`image/tiff`, `.svg`→`image/svg+xml`, `.heic`→`image/heic`, `.heif`→`image/heif`, `.avif`→`image/avif`.
- Magic-byte sniff `_sniff_image_mime`: PNG (`\x89PNG\r\n\x1a\n`), JPEG (`\xff\xd8\xff`), GIF87a/89a, BMP (`BM`), TIFF (`II*\x00`/`MM\x00*`), WEBP (`RIFF....WEBP`), SVG (`<?xml`/`<svg` leading, lowercased, first 512 bytes).
- Note: whether your chosen video model accepts every one of these image types (e.g. SVG/HEIC/AVIF) is a model-side question; this script only sends a correctly-labeled data URL.

### Example — this repo's current `config.json`

```json
{
  "model": "heygen/heygen-video-1",
  "output_dir": "videos",
  "default_duration": 5,
  "default_first_frame": "assets/cover.jpg",
  "max_concurrency": 1,
  "scenes": [
    { "file": "scenes/00_intro.txt" },
    { "file": "scenes/01_raccoon.txt", "first_frame": "assets/forest.jpg" }
  ]
}
```

### Example — generic minimal

```json
{
  "model": "your-video-model-slug",
  "output_dir": "videos",
  "default_duration": 5,
  "scenes": [
    { "file": "scenes/01_intro.txt" },
    { "file": "scenes/02_demo.txt", "duration": 8, "first_frame": "assets/keyframe.png" },
    { "file": "scenes/03_outro.txt", "first_frame": null }
  ]
}
```

Scene prompts are plain text files. This repo currently ships `scenes/00_intro.txt` + `scenes/01_raccoon.txt`, `assets/cover.jpg`, `assets/forest.jpg`, outputs in `videos/`.

---

## Usage

```sh
export OPENROUTER_API_KEY="your_api_key_here"
python3 video_gen_v1.py
```

- Runnable from **any working directory**; paths anchor to the script directory; `config.json` read from the script directory.
- No command-line arguments / no `argparse`.
- `python3 -m py_compile video_gen_v1.py` to syntax-check; nothing runs at import except `if __name__ == "__main__": main()`.

### Progress output (stdout) and errors (stderr)

- **stdout**: `Loading .../config.json`, `Config loaded successfully`, `Output directory`, `Scenes: N | max_concurrency=...`, per scene `Using reference image`, `Processing`, `Duration: Xs`, `Submitting video job...`, `Submission Status`, `Video ID`, `Poll URL`, `Reference image`, `Waiting for completion...`, per-poll `Status:`, `Downloading video...`, `Saved video:`, `Scene cost:`, retry notices, final `Done. X/N scene(s) succeeded, Y failed.`, total cost, `Concat list`, `Created concat list`, `All scenes complete!` (once, only on full success).
- **stderr**: retry notices, `Warning: missing 'status'...`, `Warning: unknown status...`, submission error body, `ERROR: scene N (...) failed: ...`, partial-failure summary, `ERROR: ... scene(s) failed. Partial results are still in ...`, `SystemExit` messages.
- API key is **never** printed.

### Exit codes

- `0` — all scenes succeeded (`All scenes complete!`).
- `1` — `SystemExit(1)` after any scene failed; **partial results remain**; `videos.txt` still written; failed scenes listed on stderr. Message: `ERROR: N scene(s) failed. Partial results are still in <output_dir>/videos.txt.`
- Non-zero `SystemExit` **with message** (no traceback), for setup problems: missing `OPENROUTER_API_KEY`; `config.json` not found; invalid JSON; non-object config; missing `model` / `output_dir` / `default_duration` / `scenes`; `scenes` not a list; invalid `model`; invalid `default_duration`. (Per-scene problems are **not** raised; they're collected in `_process_scene_safe`.)

---

## Output

### Video files

For each successful scene:

```
<output_dir>/<scene-name>_<YYYYMMDD_HHMMSS_ffffff>.<ext>
```

- `<scene-name>` (`_safe_scene_name`): `os.path.basename`, extension stripped, `_UNSAFE_NAME_CHARS = [^A-Za-z0-9._-]+` → `_`, `.strip("._-")`, fallback `scene`. **No directory component**; cannot escape `output_dir`. Original scene label (`scene["file"]`) is used for display only.
- `<timestamp>`: `datetime.now().strftime("%Y%m%d_%H%M%S_%f")` (local time, microseconds). `_unique_path` appends `_1`, `_2`, … if a name is taken. Never overwrites. `.part` temp + atomic `os.replace`.
- `<ext>` (`_guess_video_extension`): from `Content-Type` `video/*` → `mimetypes.guess_extension` if in `_VIDEO_EXTS`; else URL path suffix if in `_VIDEO_EXTS`; else `.mp4`. Known set `_VIDEO_EXTS`: `.mp4 .webm .mov .mkv .avi .m4v .mpeg .mpg .ogv`. `.mp4` is a **fallback**, not hard-coded.
- `<output_dir>` created. Output always **directly inside** it.

### `videos.txt` (FFmpeg concat list)

Always written to `<output_dir>/videos.txt`, inside `try/finally`, **even if some/all scenes failed** and even if empty. `write_concat_list`:

```
file '00_intro_20261129_130856_017937.mp4'
file '01_raccoon_20261129_130931_992435.mp4'
```

- `file '<basename>'`, one per line, `\n`, `encoding="utf-8"`, `newline=""` (no newline translation), single quote escaped `'\''`, **basename only**, **original scene order**, **successes only**, order restored after concurrency. Filenames already sanitized upstream.
- The script **does NOT run FFmpeg**. Run it yourself **from inside `output_dir`**:

  ```sh
  cd videos
  ffmpeg -f concat -safe 0 -i videos.txt -c copy final_video.mp4
  ```

  `-safe 0` is required; `-c copy` stream-copies without re-encoding (best when all inputs share codec/container; re-encode instead if formats are mixed). This is exactly the command in the script's docstring.

---

## How it works

1. **Key + config**: `_load_api_key` reads `OPENROUTER_API_KEY`, `.strip()`, non-empty required (never printed). `_build_headers` → `Authorization: Bearer <key>`, `Content-Type: application/json`. `_load_config` reads `<BASE_DIR>/config.json`, JSON object, required keys, `default_duration` validated, `scenes` list. `model` non-empty string. `output_dir` resolved (`os.path.isabs` else `BASE_DIR` + `normpath`) + `os.makedirs`. `default_first_frame` via `.get`. `max_concurrency = max(1, int(config.get("max_concurrency", 1) or 1))`. `CONFIG_FILE="config.json"`, `API="https://openrouter.ai/api/v1"`, `BASE_DIR=os.path.dirname(os.path.abspath(__file__))`.
2. **Per scene** (`_process_scene`, wrapped by `_process_scene_safe` which never raises):
   - `_resolve_scene_file` (scene must be dict; `file` required non-empty string; resolved; `os.path.isfile`);
   - read `utf-8-sig`, `.strip()`, reject empty;
   - `_resolve_duration` (absent/null → default; else `_validate_duration`);
   - `_resolve_first_frame` (absent → `default_first_frame`; null/`""` → none; string; resolved; `os.path.isfile`);
   - sanitized `scene_name`; `payload = {model, prompt, duration}` + optional `frame_images`;
   - `_submit_video_job`; `_wait_for_completion`; `_pick_video_url`; `_extract_cost(result)`; `_download_video`.
   - `_process_scene` receives `index=` but does not use it. (`_process_scene_safe` uses `index` for reporting/ordering.)
3. **POST `{API}/videos`** (`_submit_video_job`, `_request_with_retry`):
   - print `Submission Status`; if `!resp.ok`, print `resp.text` to stderr + `raise_for_status`;
   - require JSON **object** with truthy `id` **and** `polling_url`; clear `RuntimeError`, not raw `KeyError`.
   - Body `model`, `prompt`, `duration`, optional `frame_images=[{"type":"image_url","frame_type":"first_frame","image_url":{"url":"data:<mime>;base64,..."}}]`.
4. **Poll `_wait_for_completion(polling_url, headers)`** (`_request_with_retry` GET, `raise_for_status`, JSON object):
   - `status` must be string; `.strip().lower()`; print raw `Status:` (`<missing>` if absent);
   - `TERMINAL_OK={"completed"}` → return result; `TERMINAL_FAIL={"failed","cancelled","expired"}` → `RuntimeError("Generation failed:...")`;
   - missing → warn + continue; unknown → warn + continue; **always bounded**;
   - no leading sleep; `time.sleep(POLL_INTERVAL_SECONDS)` between attempts; `attempts >= MAX_POLL_ATTEMPTS` → `TimeoutError`; `time.monotonic()` deadline `POLL_TIMEOUT_SECONDS` → `TimeoutError`; transient 429/5xx retried by `_request_with_retry`.
5. **Video URL `_pick_video_url`**: first non-empty `str.strip()` string in `urls`, else `unsigned_urls`, else `RuntimeError`.
6. **Download `_download_video`** (separate `requests.get`, `stream=True`, no `Content-Type`):
   - `_download_auth_headers`: `Authorization` only if host == `openrouter.ai` or ends with `.openrouter.ai` (case-insensitive); else `{}`; **not** the OpenRouter `HEADERS`;
   - retry `MAX_RETRIES` on connection/timeout + `RETRYABLE_STATUS` (`_sleep_backoff`, `Retry-After`, `resp.close()`); `raise_for_status` after; no retry non-transient 4xx;
   - `_guess_video_extension`; `os.makedirs(output_dir, exist_ok=True)`; `_unique_path`; `.part`; `iter_content(chunk_size=65536)`; `os.replace`; `_remove_quietly(.part)`; `resp.close()`; `RuntimeError` from `last_exc`.
7. **Isolation + order + output**: `_process_scene_safe` returns `{index, ok, video_path, cost, error}`; never raises; `results[i]` by original index; sequential `for` or `ThreadPoolExecutor(max_workers=max_concurrency)` + `as_completed`; `_process_scene_safe(...)` never raises so `future.result()` is safe; `finally` collects successes in scene order → `write_concat_list(videos.txt)`; then summary + cost; `SystemExit(1)` if any failed.
8. **Cost `_extract_cost`** (see below).

### OpenRouter API contract (as implemented in code)

- Base `API = https://openrouter.ai/api/v1`.
- `POST /videos`; headers `Authorization`, `Content-Type: application/json`.
- Submission response JSON object `id`, `polling_url`.
- `GET polling_url`; `status`; `completed` / `failed` / `cancelled` / `expired`; `urls` / `unsigned_urls`.
- **Honest note carried in the script's own docstring**: it did **not** call the live OpenRouter API. The exact server schema, exact status strings, whether `urls` are pre-signed, and whether non-`.mp4` outputs occur are taken from the original script + its README and **not re-verified online**; inference (image types, video extension, auth-on-download) uses safe fallbacks. **Check current OpenRouter docs for `POST /videos`** before relying on exact field names; model availability + pricing are per your account. (`requests` version not pinned inside the script.)

### Retry / timeout / polling constants (code defaults; **no CLI/env override**)

| Constant | Value | Meaning |
|---|---|---|
| `REQUEST_TIMEOUT` | `(10, 60)` | connect, read seconds for every HTTP call |
| `MAX_RETRIES` | `3` | retries **after** first attempt |
| `RETRY_BACKOFF_SECONDS` | `1.0` | base; `delay = 1.0 * 2**(attempt-1)` |
| `RETRY_BACKOFF_MAX_SECONDS` | `30.0` | cap; numeric `Retry-After` → `max(delay, retry_after)`, still capped |
| `RETRYABLE_STATUS` | `{429, 500, 502, 503, 504}` | retried; other 4xx not; persistent → caller `raise_for_status` |
| `DOWNLOAD_CHUNK_SIZE` | `1024*64` | 64 KiB streaming |
| `POLL_INTERVAL_SECONDS` | `10` | sleep between polls |
| `MAX_POLL_ATTEMPTS` | `120` | hard cap; `TimeoutError` |
| `POLL_TIMEOUT_SECONDS` | `60*60` | 3600s per-scene deadline; `TimeoutError` |
| `TERMINAL_OK` | `{"completed"}` | |
| `TERMINAL_FAIL` | `{"failed","cancelled","expired"}` | |
| `DEFAULT_MAX_CONCURRENCY` | `1` | |
| `TIMESTAMP_FORMAT` | `"%Y%m%d_%H%M%S_%f"` | output timestamps |
| `CONFIG_FILE` | `"config.json"` | |
| `API` | `https://openrouter.ai/api/v1` | |
| `API_KEY_ENV` | `OPENROUTER_API_KEY` | |

`_request_with_retry`: retries `requests.exceptions.ConnectionError` / `Timeout`; retryable status → retry then **return final response** (caller `raise_for_status`); `_sleep_backoff` honors numeric `Retry-After`; stderr retry notices. Connection/timeout on download retried separately. (The `requests` version is not pinned; `REQUEST_TIMEOUT`, `POLL_INTERVAL_SECONDS`, etc. are module constants you can edit in source, not env/CLI.)

### Cost reporting (exact; no invention)

Only values OpenRouter actually returns; nothing computed from pricing tables; no claims that any model (e.g. `heygen/heygen-video-1`, `tbc/mischief-1`, …) costs more or less; **check OpenRouter pricing for your `model`.**

- Per scene `Scene cost: $X.XXXX` or `unknown (not reported by OpenRouter)`; `None` in result if absent.
- Final `Total cost: $X.XXXX` over known scenes `(+N scene(s) unknown)`, or `unknown (no cost reported by OpenRouter for any scene)`.
- `_extract_cost` scans **case-insensitively**, nested dicts/lists, `_depth ≤ 4`, lists summed, `bool` rejected, numeric strings accepted (leading `$` trimmed). Candidate `_COST_KEYS`: `cost, cost_usd, costUsd, cost_usd_cents, total_cost, totalCost, total_cost_usd, totalCostUsd, total_usd, totalUsd, usd, amount_usd, amountUsd, price, price_usd, priceUsd, charged_amount, chargedAmount, spend, spent`. `_CENTS_KEYS={cost_usd_cents, costUsdCents}`; numeric keys in `_CENTS_KEYS` are ÷100. **Nuance (verified against code):** matching requires a `_COST_KEYS` entry — `cost_usd_cents` ∈ `_COST_KEYS`, but `costUsdCents` ∉ `_COST_KEYS`, so a `costUsdCents` field currently returns nothing; `cost_usd_cents` numeric → ÷100. `_NEST_KEYS`: `usage, pricing, cost, costs, cost_breakdown, costBreakdown, billing, meta, data, result, usage_details, usageDetails`, plus a fallback scan of remaining nested values. `_format_cost` `$.4f`.

### Concurrency semantics

`max_concurrency <= 1 or n <= 1` → sequential in scene order. Else `ThreadPoolExecutor(max_workers=max_concurrency)`, submit all, `as_completed`, fill `results[i]`. Per-scene isolation means one thread's failure doesn't propagate. Output filenames get unique timestamps + `_unique_path`. Concat list uses original scene order, successes only. (`max_concurrency` parsing `int(... or 1)` + `max(1, ...)`.)

---

## Security notes

- **Key source**: `OPENROUTER_API_KEY` environment variable only; trimmed; missing/blank → `SystemExit`; **never printed**; not stored in repo; no `.env` reading inside the script; recommend secret manager + `.gitignore`. (`.strip()`.)
- **No key leakage on download**: `_download_auth_headers` sends `Authorization: Bearer <key>` **only** to host `openrouter.ai` or `*.openrouter.ai`; **nothing** sent to third-party/CDN/pre-signed `video_url`. `Content-Type` not sent on downloads. Error bodies printed are server responses, not secrets.
- **Polling nuance (honest)**: `polling_url` is taken from the OpenRouter submission response and queried with the **full `headers` including `Authorization`**. The code does **not** re-validate the polling host the way it validates the final `video_url` host. Given `polling_url` originates from `POST {API}/videos`, this is expected, but it's a distinction from the video-download protection. If you need strict host pinning, patch `_wait_for_completion`.
- **`video_url` source**: first `urls` / `unsigned_urls` entry from the API; downloaded over HTTPS as returned; auth restricted as above; streamed; atomic.
- **Output safety**: scene names sanitized; no directory escape; output always inside `output_dir`; never overwrite (`_unique_path`); `.part` + `os.replace`. **Input** scene `file` / `first_frame` may point to any absolute path (user-controlled) and is read; outputs aren't derived from input names beyond sanitized basename.
- **Reference image sent to OpenRouter** as base64 data URL in the request body.
- **No extra network**: only OpenRouter API + returned `polling_url` + returned `video_url` host. No telemetry.
- **Hard-line posture** in the tool itself: clear errors, no silent mislabeling (unknown image type rejected; unknown status not treated as completion; no `.mp4` mislabeling; no invented cost; no invented model availability).

---

## Project layout (this repo)

```
video_pooper/
├── video_gen_v1.py      # the generator (this README documents it)
├── config.json          # model/output/scenes config
├── scenes/
│   ├── 00_intro.txt
│   └── 01_raccoon.txt
├── assets/
│   ├── cover.jpg        # default_first_frame
│   └── forest.jpg       # per-scene first_frame for 01_raccoon
└── videos/              # output_dir; created; <scene>_<ts>.<ext> + videos.txt
    └── videos.txt
```

---

## Troubleshooting

- **`ERROR: OPENROUTER_API_KEY environment variable is not set.`** → `export OPENROUTER_API_KEY=...`; non-blank.
- **`ERROR: config file not found` / `invalid JSON` / `must contain a JSON object`** → `<script-dir>/config.json`; valid JSON object.
- **`ERROR: config missing required key: ...`** → `model`, `output_dir`, `default_duration`, `scenes`.
- **`ERROR: config 'scenes' must be a list`** → array of scene objects.
- **`ERROR: config 'model' must be a non-empty string`** → valid video model slug; confirm it's available on your OpenRouter account.
- **Duration errors** → integer seconds `> 0`, whole number; not bool/NaN/inf/`5.5`/`0`/`-1`/`""`; `null`/absent → default; `default_duration` invalid → `SystemExit`.
- **`Scene must be an object` / `Scene missing required 'file' key` / `Scene prompt file not found` / `Scene prompt file is empty`** → `file` required; path (script-dir-relative or absolute); exists; UTF-8; non-empty; BOM ok. Per-scene → collected, doesn't stop others.
- **`first_frame image not found` / `Unsupported/unknown reference image type` / `Reference image is empty` / `Reference image not found`** → existing readable image; supported types; `null`/`""` to disable; absent → `default_first_frame`.
- **Submission `Submission Status` not 2xx / body printed / `raise_for_status`** → key, model slug, quota, request body; retried `429/5xx` first (`MAX_RETRIES`, `Retry-After`).
- **`Submission response missing 'id'` / `missing 'polling_url'` / `non-JSON body`** → unexpected API response; check OpenRouter `POST /videos` docs/version.
- **`Generation failed` (`failed`/`cancelled`/`expired`)** → model-side; scene recorded failed; others continue.
- **`Polling exceeded MAX_POLL_ATTEMPTS=120` / `Polling exceeded 3600s deadline` (`TimeoutError`)** → slow/failed job; scene recorded failed. Unknown/missing `status` only warns.
- **`No video URL found`** → completed but no `urls`/`unsigned_urls`.
- **Download errors / `Download failed after retries` / non-transient 4xx** → URL expiry, network, auth on host; `.part` cleaned; scene failed. Verify pre-signed URL handling against live API.
- **`Done. X/N scene(s) succeeded, Y failed.` + `SystemExit(1)`** → inspect stderr per scene; **`videos.txt` still has successes**; re-run to retry failed (new outputs; never overwrites).
- **`Total cost: unknown`** → OpenRouter didn't report cost fields; not a bug; no pricing inference. Check OpenRouter billing/pricing.
- **FFmpeg concat issues** → run **from inside `output_dir`**; `-safe 0`; `videos.txt` has basenames; empty list if no successes; mixed formats may need re-encode; ensure FFmpeg installed (not invoked by script).
- **`ValueError` from `max_concurrency`** → honest limitation: `int(config.get("max_concurrency", 1) or 1)` isn't wrapped in `SystemExit` like `default_duration`; use an integer `≥1`. (Similarly `output_dir` isn't type-checked as string up front.)

---

## Honest limitations (from code + docstring)

- **Not verified against the live OpenRouter API**; schema/status/pre-signed/format claims taken from original + README; safe fallbacks; check current OpenRouter docs. (Restates script honesty note.)
- `requests` **not pinned** inside script; Python **3.10+**; no `requirements.txt` shipped; `requests` must be installed.
- **No FFmpeg invocation**; `videos.txt` only.
- **No CLI args**; constants are module-level; `CONFIG_FILE`/`API`/`OPENROUTER_API_KEY` not env-configurable (only `OPENROUTER_API_KEY` value is env).
- Per-scene unknown `status` tolerated but bounded; missing `status` warned; non-JSON poll/submission → error; `status` matching trimmed/case-insensitive.
- Cost reporting is **best-effort passthrough**; "unknown" ≠ zero; total excludes unknown; no pricing computation; model pricing not verified.
- `max_concurrency` `int()` conversion not `SystemExit`-wrapped; `output_dir` type not pre-validated; `index` accepted but unused in `_process_scene`. (Small code-level notes.)
- Timestamps use local `datetime.now()`; uniqueness via `_unique_path`, not a global lock (per-scene unique names + `_unique_path` check).
- `_request_with_retry` returns persistent retryable responses; caller raises. `Retry-After` numeric only. `mimetypes` results environment-dependent; fallbacks provided.
- Script's docstring names it `opencode_video_gen.py` while the file here is `video_gen_v1.py`; provenance `video_gen.py` / `opencode_analysis` not in repo. (Documentation accuracy.)

---

## Development

- Syntax check: `python3 -m py_compile video_gen_v1.py`.
- Run: `OPENROUTER_API_KEY=... python3 video_gen_v1.py`.
- Edit tuning constants in source (`POLL_INTERVAL_SECONDS`, `MAX_POLL_ATTEMPTS`, `POLL_TIMEOUT_SECONDS`, `MAX_RETRIES`, `RETRY_BACKOFF_*`, `REQUEST_TIMEOUT`, `RETRYABLE_STATUS`, `DOWNLOAD_CHUNK_SIZE`, `_VIDEO_EXTS`, `_IMAGE_MIME_BY_EXT`, cost keys, `TERMINAL_*`, `_UNSAFE_NAME_CHARS`, `TIMESTAMP_FORMAT`, `CONFIG_FILE`, `API`, `API_KEY_ENV`, `BASE_DIR`).
- No test suite ships; per-scene isolation + retries are the robustness story.

---

## License

No license file is included. Add a `LICENSE` (e.g. MIT/Apache-2.0) before publishing if you want reuse terms.
