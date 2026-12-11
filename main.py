"""
Media downloader backend (FastAPI + yt-dlp + FFmpeg).

Endpoints
  GET /api/info?url=...                      -> title, thumbnail, available video heights
  GET /api/download?url=...&kind=...&quality -> streams the finished file

Only use this for content you own, that is licensed for download
(Creative Commons / public domain), or that you otherwise have permission to save.
"""

import os
import re
import shutil
import tempfile
import threading
import time
import base64
from collections import defaultdict, deque
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

# ----------------------------------------------------------------- settings
MAX_DURATION = int(os.getenv("MAX_DURATION", 3600))        # seconds
MAX_CONCURRENT = int(os.getenv("MAX_CONCURRENT", 2))       # parallel downloads
RATE_LIMIT = int(os.getenv("RATE_LIMIT", 10))              # requests...
RATE_WINDOW = int(os.getenv("RATE_WINDOW", 60))            # ...per window (s)
COOKIE_FILE = os.getenv("YTDLP_COOKIES")                   # mounted secret file path
COOKIE_CONTENT = os.getenv("YTDLP_COOKIES_CONTENT")       # optional Netscape cookie text
COOKIE_BASE64 = os.getenv("YTDLP_COOKIES_BASE64")          # optional base64 cookie text

VIDEO_HEIGHTS = [144, 240, 360, 480, 720, 1080, 1440, 2160]
AUDIO_BITRATES = [128, 192, 256, 320]
ALLOWED_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com",
    "music.youtube.com", "youtu.be",
}

BASE_DIR = Path(__file__).parent
app = FastAPI(title="ytdownload")

slots = threading.BoundedSemaphore(MAX_CONCURRENT)
hits: dict[str, deque] = defaultdict(deque)
hits_lock = threading.Lock()


# ------------------------------------------------------------------ helpers
def resolve_cookie_file() -> str | None:
    if COOKIE_FILE:
        path = Path(COOKIE_FILE)
        if path.is_file():
            return str(path)

    cookie_text = COOKIE_CONTENT
    if not cookie_text and COOKIE_BASE64:
        try:
            cookie_text = base64.b64decode(COOKIE_BASE64, validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None

    if cookie_text:
        path = Path(tempfile.gettempdir()) / "ytdlp-cookies.txt"
        path.write_text(cookie_text, encoding="utf-8")
        path.chmod(0o600)
        return str(path)

    return None


COOKIE_FILE = resolve_cookie_file()


def rate_limit(request: Request) -> None:
    # Behind a reverse proxy, configure uvicorn with --proxy-headers so
    # request.client.host is the real client IP.
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with hits_lock:
        q = hits[ip]
        while q and now - q[0] > RATE_WINDOW:
            q.popleft()
        if len(q) >= RATE_LIMIT:
            raise HTTPException(429, "Too many requests. Wait a minute and try again.")
        q.append(now)


def check_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ALLOWED_HOSTS:
        raise HTTPException(400, "Enter a valid YouTube link.")
    return url.strip()


def ydl_opts(**extra) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 5,
        "fragment_retries": 5,
        "extractor_retries": 3,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        },
    }
    js_runtime = shutil.which("deno") or shutil.which("node")
    if js_runtime:
        runtime_name = "deno" if Path(js_runtime).name.lower().startswith("deno") else "node"
        opts["js_runtimes"] = {runtime_name: {"path": js_runtime}}
    if COOKIE_FILE:
        opts["cookiefile"] = COOKIE_FILE
    opts.update(extra)
    return opts


def clean_error(exc: Exception) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(exc))      # strip ANSI colours
    msg = msg.replace("ERROR: ", "").strip()
    if "Sign in to confirm" in msg or "not a bot" in msg:
        return "YouTube is temporarily blocking this server. Configure YTDLP_COOKIES or YTDLP_COOKIES_CONTENT."
    return msg.splitlines()[0][:300] if msg else "Something went wrong."


def cleanup(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def download_with_retry(opts: dict, url: str) -> dict:
    last_error = None
    for attempt in range(3):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                data = ydl.extract_info(url, download=False)
                if data.get("is_live"):
                    raise HTTPException(400, "Live streams can’t be downloaded.")
                if (data.get("duration") or 0) > MAX_DURATION:
                    raise HTTPException(
                        400, f"Videos longer than {MAX_DURATION // 60} minutes aren’t supported."
                    )
                ydl.process_video_result(data, download=True)
                return data
        except HTTPException:
            raise
        except yt_dlp.utils.DownloadError as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise last_error


# ---------------------------------------------------------------- endpoints
@app.get("/api/info")
def info(request: Request, url: str = Query(..., max_length=300)):
    rate_limit(request)
    url = check_url(url)
    try:
        with yt_dlp.YoutubeDL(ydl_opts()) as ydl:
            data = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        raise HTTPException(400, clean_error(e))

    if data.get("is_live"):
        raise HTTPException(400, "Live streams can’t be downloaded.")

    max_h = max(
        (f.get("height") or 0 for f in data.get("formats", []) if f.get("vcodec") != "none"),
        default=0,
    )
    heights = [h for h in VIDEO_HEIGHTS if h <= max_h] or ([max_h] if max_h else [])

    return {
        "title": data.get("title"),
        "uploader": data.get("uploader"),
        "duration": data.get("duration"),
        "thumbnail": data.get("thumbnail"),
        "too_long": bool(data.get("duration") and data["duration"] > MAX_DURATION),
        "max_duration": MAX_DURATION,
        "video_heights": heights,
        "audio_bitrates": AUDIO_BITRATES,
    }


@app.get("/api/download")
def download(
    request: Request,
    url: str = Query(..., max_length=300),
    kind: Literal["video", "audio"] = "video",
    quality: int = 720,
):
    rate_limit(request)
    url = check_url(url)

    if kind == "video" and not 100 <= quality <= 4320:
        raise HTTPException(400, "Invalid video quality.")
    if kind == "audio" and quality not in AUDIO_BITRATES:
        raise HTTPException(400, "Invalid audio bitrate.")

    if not slots.acquire(blocking=False):
        raise HTTPException(503, "The server is busy. Try again in a moment.")

    tmp = tempfile.mkdtemp(prefix="dl_")
    try:
        if kind == "video":
            opts = ydl_opts(
                outtmpl=f"{tmp}/media.%(ext)s",
                format=(
                    f"bv*[height<={quality}][ext=mp4]+ba[ext=m4a]/"
                    f"bv*[height<={quality}]+ba/b[height<={quality}]/b"
                ),
                merge_output_format="mp4",
            )
            suffix, mime, tag = ".mp4", "video/mp4", f" [{quality}p]"
        else:
            opts = ydl_opts(
                outtmpl=f"{tmp}/media.%(ext)s",
                format="bestaudio/best",
                postprocessors=[{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": str(quality),
                }],
            )
            suffix, mime, tag = ".mp3", "audio/mpeg", f" [{quality}kbps]"

        data = download_with_retry(opts, url)

        files = [p for p in Path(tmp).iterdir() if p.suffix == suffix]
        if not files:
            raise HTTPException(500, "Conversion failed. Is FFmpeg installed?")

        title = yt_dlp.utils.sanitize_filename(data.get("title") or "download")[:120]
        return FileResponse(
            files[0],
            media_type=mime,
            filename=f"{title}{tag}{suffix}",
            background=BackgroundTask(cleanup, tmp),
        )
    except HTTPException:
        cleanup(tmp)
        raise
    except yt_dlp.utils.DownloadError as e:
        cleanup(tmp)
        raise HTTPException(400, clean_error(e))
    except Exception:
        cleanup(tmp)
        raise HTTPException(500, "Unexpected server error.")
    finally:
        slots.release()


# ----------------------------------------------------------------- frontend
@app.get("/")
def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
