# Wavecut

A local React, Vite, and Tailwind CSS app with a FastAPI backend. Paste a YouTube video or Shorts URL, preview its metadata, choose an audio format and optional trim, then download the result. Use videos you have permission to download.

## Project structure

```text
wavecut-pro/
├── README.md
├── .gitignore
├── backend/
│   ├── main.py              # API, yt-dlp, FFmpeg, cleanup and rate limits
│   └── requirements.txt     # Python dependencies
└── frontend/
    ├── .env.example         # API proxy target
    ├── index.html
    ├── package.json
    ├── package-lock.json
    ├── vite.config.js
    └── src/
        ├── main.jsx         # React interface
        └── styles.css       # Tailwind entry point and interface styles
```

## 1. Install dependencies

- [Python 3.11 or newer](https://www.python.org/downloads/)
- [Node.js 22.12 or newer](https://nodejs.org/en/download) with npm
- [FFmpeg and FFprobe](https://ffmpeg.org/download.html) on PATH. Use an FFmpeg build with `libmp3lame` and `libopus` encoders.
- [Deno](https://deno.com/) on PATH for yt-dlp’s YouTube JavaScript support. The Python install in step 2 installs yt-dlp and its companion `yt-dlp-ejs` package. See the [yt-dlp dependency guide](https://github.com/yt-dlp/yt-dlp#dependencies).

Open a fresh terminal after changing PATH. Confirm the commands resolve with `node --version`, `npm --version`, `ffmpeg -version`, `ffprobe -version`, and `deno --version`.

## 2. Run FastAPI

Extract the ZIP and open a terminal in the extracted `wavecut-pro` folder.

**Windows PowerShell**

```powershell
cd backend
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

**macOS or Linux**

```bash
cd backend
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

Keep the server running. The API docs are at [127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

## 3. Run React

Open a second terminal in the extracted `wavecut-pro` folder and run:

```bash
cd frontend
npm ci
npm run dev
```

Open [127.0.0.1:5173](http://127.0.0.1:5173). To build the frontend, run `npm run build`. To serve the production build locally while FastAPI is running, use `npm run preview` and open the URL printed by Vite.

## Configuration

Defaults work without environment files. Set backend variables in the terminal that starts Uvicorn. For example, use `$env:WAVECUT_TTL = "180"` in PowerShell or `export WAVECUT_TTL=180` in Bash. For the frontend, copy `frontend/.env.example` to `frontend/.env.local` only if the API port or address changes, then restart Vite.

| Variable | Default | Purpose |
| --- | --- | --- |
| `WAVECUT_MAX_DURATION` | `3600` | Maximum full video duration in seconds |
| `WAVECUT_MAX_JOBS` | `2` | Maximum concurrent and pending-download conversion jobs |
| `WAVECUT_TTL` | `300` | Seconds before an unused result expires |
| `WAVECUT_FFMPEG` | `ffmpeg` | FFmpeg command name or absolute binary path |
| `WAVECUT_API_TARGET` | `http://127.0.0.1:8000` | FastAPI target used by Vite’s proxy |

## Conversion and limits

- The API extracts a YouTube video ID and builds a canonical URL before calling yt-dlp. The source audio size is capped at 200 MB where yt-dlp can determine it. Conversion is limited to individual videos with a known duration.
- FFmpeg encodes MP3, M4A (AAC), WAV (16-bit PCM), and OPUS. Compressed formats offer 128, 192, and 320 kbps targets. WAV bitrate follows the source sample rate and channel count.
- Title and channel are saved as title and artist tags. Available thumbnails are embedded as cover art. WAV cover art uses an ID3 chunk, which some players ignore.
- The interface polls job state and starts a streamed, single-use download when the file is ready. The server removes the file after streaming it. Unused results expire after five minutes by default, with cleanup checks every ten seconds.
- The server allows four conversion requests and twelve preview requests per minute per client IP. Keep one Uvicorn worker because jobs and rate limits are held in process memory. This configuration is for local use.
- If YouTube starts rejecting requests, upgrade `yt-dlp[default]` inside the same virtual environment and check the FastAPI console. Private, age-restricted, and region-locked videos are reported when yt-dlp identifies the restriction.
