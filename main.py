import asyncio
import base64
from collections import defaultdict, deque
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from typing import Literal
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

MAX_DURATION = int(os.getenv("WAVECUT_MAX_DURATION", "3600"))
TTL = int(os.getenv("WAVECUT_TTL", "300"))
MAX_JOBS = int(os.getenv("WAVECUT_MAX_JOBS", "2"))
FFMPEG = os.getenv("WAVECUT_FFMPEG", "ffmpeg")
FORMATS = {
    "mp3": ("libmp3lame", "audio/mpeg"),
    "m4a": ("aac", "audio/mp4"),
    "wav": ("pcm_s16le", "audio/wav"),
    "opus": ("libopus", "audio/ogg"),
}
logger = logging.getLogger("uvicorn.error")


class MediaError(Exception):
    pass


class VideoRequest(BaseModel):
    url: str = Field(max_length=2048)


class ConversionRequest(VideoRequest):
    format: Literal["mp3", "m4a", "wav", "opus"] = "mp3"
    bitrate: Literal[128, 192, 320] = 192
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, gt=0)


def video_id(value):
    try:
        url = urlsplit(value.strip())
        if url.scheme not in {"http", "https"}:
            raise ValueError
        host = url.netloc.lower()
        if host == "youtu.be":
            candidate = url.path.removeprefix("/").removesuffix("/")
        elif host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
            if url.path == "/watch":
                candidate = parse_qs(url.query).get("v", [""])[0]
            else:
                match = re.fullmatch(r"/shorts/([^/]+)/?", url.path)
                candidate = match[1] if match else ""
        else:
            candidate = ""
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
            return candidate
    except ValueError:
        pass
    raise HTTPException(400, "Enter a valid YouTube video or Shorts URL.")


def yt_command(identifier, *options):
    # Only the validated video ID reaches yt-dlp. Ignore machine-wide configs
    # so this service does not silently inherit cookies or downloader commands.
    return [
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
        "--socket-timeout", "20", "--retries", "2", *options,
        "--", f"https://www.youtube.com/watch?v={identifier}",
    ]


def source_error(output):
    lower = output.lower()
    if "certificate_verify_failed" in lower:
        return "The server could not verify YouTube’s TLS certificate. Check the server’s certificate trust settings."
    if "private video" in lower:
        return "This video is private."
    if any(term in lower for term in ("confirm your age", "age-restricted", "age restriction")):
        return "This video is age-restricted and requires YouTube sign-in."
    if any(term in lower for term in ("your country", "your region", "geo-restricted")):
        return "This video is unavailable in the server’s region."
    if any(term in lower for term in ("confirm you", "http error 429", "http error 403")):
        return "YouTube blocked the server’s request. Try again later or update yt-dlp."
    if "no longer available" in lower or "video unavailable" in lower or "has been removed" in lower:
        return "This video is unavailable or has been removed."
    return "Could not retrieve this video. Check the link and the server log."


async def run(command, timeout, on_line=None):
    # No shell is involved. Stream machine-readable progress from child stdout
    # and retain only the tail of its combined output for error diagnostics.
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL, limit=2**22,
    )
    output = deque(maxlen=64)
    try:
        async with asyncio.timeout(timeout):
            async for raw in process.stdout:
                line = raw.decode("utf-8", errors="replace").strip()
                output.append(line)
                if on_line:
                    on_line(line)
            return await process.wait(), list(output)
    except TimeoutError as exc:
        raise MediaError("The operation timed out. Try a shorter video.") from exc
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


def check_dependencies():
    if importlib.util.find_spec("yt_dlp") is None or not shutil.which(FFMPEG):
        raise HTTPException(503, "Install yt-dlp and FFmpeg on the server first.")


async def inspect_video(identifier):
    code, lines = await run(yt_command(identifier, "--skip-download", "--dump-single-json"), 60)
    if code:
        logger.warning("yt-dlp preview: %s", "\n".join(lines[-6:]))
        raise MediaError(source_error("\n".join(lines)))
    try:
        data = json.loads(next(line for line in reversed(lines) if line.startswith("{")))
        duration = float(data.get("duration") or 0)
    except (StopIteration, ValueError, TypeError) as exc:
        raise MediaError("YouTube returned incomplete video details.") from exc
    if data.get("live_status") in {"is_live", "is_upcoming"} or not duration > 0:
        raise MediaError("Choose a video with a known duration. Live and upcoming streams are unsupported.")
    if duration > MAX_DURATION:
        raise MediaError(f"This video exceeds the {MAX_DURATION / 60:g}-minute duration limit.")
    return {
        "title": data.get("title") or identifier,
        "channel": data.get("channel") or data.get("uploader") or "Unknown channel",
        "duration": duration,
        "thumbnail": f"https://i.ytimg.com/vi/{identifier}/hqdefault.jpg",
    }


def download_name(title, extension):
    clean = "".join(char for char in unicodedata.normalize("NFC", title)
                    if not unicodedata.category(char).startswith("C"))
    clean = re.sub(r'[<>:"/\\|?*]', "_", clean).strip(" .")[:90].rstrip(" .")
    if re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", clean):
        clean = "_" + clean
    return f"{clean or 'audio'}.{extension}"


def add_cover_tags(output, cover, metadata, kind):
    if kind == "opus":
        from mutagen.flac import Picture
        from mutagen.oggopus import OggOpus
        picture = Picture()
        picture.type, picture.mime, picture.data = 3, "image/jpeg", cover.read_bytes()
        audio = OggOpus(output)
        audio["metadata_block_picture"] = [base64.b64encode(picture.write()).decode("ascii")]
    else:
        from mutagen.id3 import APIC, TIT2, TPE1
        from mutagen.wave import WAVE
        audio = WAVE(output)
        if audio.tags is None:
            audio.add_tags()
        audio.tags.add(TIT2(encoding=3, text=[metadata["title"]]))
        audio.tags.add(TPE1(encoding=3, text=[metadata["channel"]]))
        audio.tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover.read_bytes()))
    audio.save()


@dataclass
class Job:
    owner: str
    status: str = "fetching"
    progress: int | None = None
    error: str | None = None
    expires: float = float("inf")
    folder: Path | None = None
    output: Path | None = None
    filename: str = ""
    mime: str = ""
    task: asyncio.Task | None = field(default=None, repr=False)


jobs = {}
limits = defaultdict(deque)
preview_slots = asyncio.Semaphore(4)


def discard(key):
    job = jobs.pop(key, None)
    if job and job.folder:
        shutil.rmtree(job.folder, ignore_errors=True)


def rate_limit(request, bucket, maximum):
    # Use the peer IP. Forwarding headers from arbitrary clients are untrusted.
    owner = request.client.host if request.client else "local"
    history = limits[owner, bucket]
    now = time.monotonic()
    while history and history[0] <= now - 60:
        history.popleft()
    if len(history) >= maximum:
        raise HTTPException(429, "Too many requests. Wait a minute and try again.", headers={"Retry-After": "60"})
    history.append(now)
    return owner


@asynccontextmanager
async def lifespan(app):
    with tempfile.TemporaryDirectory(prefix="wavecut-") as root:
        app.state.root = Path(root)

        async def sweep():
            while True:
                await asyncio.sleep(10)
                now = time.monotonic()
                for key, job in list(jobs.items()):
                    if job.expires <= now:
                        discard(key)
                for key, history in list(limits.items()):
                    if not history or history[-1] <= now - 60:
                        del limits[key]

        cleaner = asyncio.create_task(sweep())
        try:
            yield
        finally:
            active = [job.task for job in jobs.values() if job.task and not job.task.done()]
            for task in [cleaner, *active]:
                task.cancel()
            await asyncio.gather(cleaner, *active, return_exceptions=True)
            jobs.clear()
            limits.clear()


app = FastAPI(title="Wavecut", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.exception_handler(MediaError)
async def media_error_handler(_request, error):
    return JSONResponse({"detail": str(error)}, status_code=422)


@app.post("/api/preview")
async def preview(body: VideoRequest, request: Request):
    rate_limit(request, "preview", 12)
    identifier = video_id(body.url)
    check_dependencies()
    if preview_slots.locked():
        raise HTTPException(503, "All preview slots are busy. Try again shortly.")
    async with preview_slots:
        return await inspect_video(identifier)


async def convert(job, identifier, body, root):
    try:
        metadata = await inspect_video(identifier)
        start = body.start if body.start is not None else 0
        end = body.end if body.end is not None else metadata["duration"]
        if not 0 <= start < end <= metadata["duration"]:
            raise MediaError("Trim times must be in order and within the video’s duration.")

        job.folder = Path(tempfile.mkdtemp(dir=root))
        source_template = job.folder / "source.%(ext)s"

        def downloading(line):
            match = re.search(r"^download:\s*([0-9.]+)%", line)
            if match:
                job.progress = min(100, int(float(match[1])))

        # Fetch only the best audio stream and request a JPEG cover in the same job.
        code, lines = await run(yt_command(
            identifier, "-f", "bestaudio", "--max-filesize", "200M",
            "--match-filters", f"!is_live & duration <= {MAX_DURATION}",
            "--write-thumbnail", "--convert-thumbnails", "jpg",
            "--ffmpeg-location", shutil.which(FFMPEG),
            "--newline", "--progress-template", "download:download:%(progress._percent_str)s",
            "-o", str(source_template),
        ), 420, downloading)
        sources = [file for file in job.folder.glob("source.*")
                   if file.suffix.lower() in {".m4a", ".webm", ".opus", ".ogg", ".mp4", ".aac"}]
        if code or not sources:
            logger.warning("yt-dlp download: %s", "\n".join(lines[-6:]))
            raise MediaError(source_error("\n".join(lines)))

        job.status, job.progress = "converting", 0
        output = job.folder / f"audio.{body.format}"
        cover = job.folder / "source.jpg"
        codec, mime = FORMATS[body.format]
        command = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                   "-progress", "pipe:1", "-nostats", "-ss", str(start), "-i", str(sources[0])]
        embed_image = cover.is_file() and body.format in {"mp3", "m4a"}
        if embed_image:
            command += ["-i", str(cover)]
        command += ["-map", "0:a:0", "-map_metadata", "-1", "-c:a", codec]
        if body.format != "wav":
            command += ["-b:a", f"{body.bitrate}k"]
        if embed_image:
            command += ["-map", "1:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic",
                        "-metadata:s:v:0", "title=Cover", "-metadata:s:v:0", "comment=Cover (front)"]
        if body.format == "m4a":
            command += ["-movflags", "+faststart"]
        command += ["-metadata", f"title={metadata['title']}", "-metadata", f"artist={metadata['channel']}",
                    "-t", str(end - start), str(output)]

        def encoding(line):
            if line.startswith("out_time_us=") and line[12:].lstrip("-").isdigit():
                seconds = int(line[12:]) / 1_000_000
                job.progress = max(0, min(99, int(100 * seconds / (end - start))))

        # FFmpeg reports encoded time. Map only audio and an optional still cover.
        code, lines = await run(command, 240, encoding)
        if code or not output.is_file():
            logger.warning("FFmpeg: %s", "\n".join(lines[-6:]))
            raise MediaError("FFmpeg could not encode this audio. Check the server log.")
        if cover.is_file() and body.format in {"opus", "wav"}:
            await asyncio.to_thread(add_cover_tags, output, cover, metadata, body.format)
        for file in job.folder.iterdir():
            if file != output:
                file.unlink()
        job.output, job.mime = output, mime
        job.filename = download_name(metadata["title"], body.format)
        job.status, job.progress = "ready", 100
    except MediaError as exc:
        job.status, job.error = "error", str(exc)
    except Exception:
        logger.exception("Conversion failed")
        job.status, job.error = "error", "The server could not finish the conversion."
    finally:
        job.expires = time.monotonic() + TTL
        if job.status == "error" and job.folder:
            shutil.rmtree(job.folder, ignore_errors=True)


@app.post("/api/jobs", status_code=202)
async def start_job(body: ConversionRequest, request: Request):
    owner = rate_limit(request, "conversion", 4)
    identifier = video_id(body.url)
    check_dependencies()
    if (body.start is None) != (body.end is None) or (
        body.start is not None and body.end <= body.start
    ):
        raise HTTPException(400, "Enter both trim times, with the end after the start.")
    if sum(job.status in {"fetching", "converting", "ready", "downloading"} for job in jobs.values()) >= MAX_JOBS:
        raise HTTPException(503, "All conversion slots are busy. Try again shortly.")
    key = uuid4().hex
    job = jobs[key] = Job(owner)
    job.task = asyncio.create_task(convert(job, identifier, body, request.app.state.root))
    return {"id": key}


def find_job(key, request):
    job = jobs.get(key)
    owner = request.client.host if request.client else "local"
    if not job or job.owner != owner or job.expires <= time.monotonic():
        raise HTTPException(404, "This conversion has expired or already been downloaded.")
    return job


@app.get("/api/jobs/{key}")
async def status(key: str, request: Request):
    job = find_job(key, request)
    return JSONResponse({"status": job.status, "progress": job.progress, "error": job.error},
                        headers={"Cache-Control": "no-store"})


@app.get("/api/jobs/{key}/download")
async def download(key: str, request: Request):
    job = find_job(key, request)
    if job.status != "ready":
        raise HTTPException(409, "The audio is not available for download.")
    job.status, job.expires = "downloading", time.monotonic() + max(TTL, 900)
    # Download is single-use. Disable ranges so a partial request cannot consume it.
    request.scope["headers"] = [(name, value) for name, value in request.scope["headers"] if name != b"range"]
    return FileResponse(job.output, media_type=job.mime, filename=job.filename,
                        headers={"Cache-Control": "no-store", "Accept-Ranges": "none"},
                        background=BackgroundTask(discard, key))
