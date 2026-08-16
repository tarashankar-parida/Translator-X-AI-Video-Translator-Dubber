# Translator X

Translate video subtitles or generate a translated voice track from an uploaded video or a supported public video URL.

## Features

- Subtitle generation in eight target languages
- Voice dubbing with Microsoft Edge neural voices
- Drag-and-drop file upload and URL processing
- Docker configuration with FFmpeg included, ready for Render or any Docker host

## Run locally

Prerequisites: Python 3.11+, [FFmpeg](https://ffmpeg.org/download.html), and internet access for Whisper, translation, and text-to-speech services.

```bash
python -m venv .venv
.venv\\Scripts\\activate
pip install -r requirements.txt
python app.py
```

Open `http://localhost:5000`.

If FFmpeg is not already on your PATH in Windows, set its folder for the current terminal:

```powershell
$env:FFMPEG_BIN = 'D:\\ffmpeg\\bin'
python app.py
```

## Deploy with Docker / Render

The included `Dockerfile` installs FFmpeg and starts the app through Gunicorn. Push this repository to GitHub, create a Render **Web Service**, connect the repository, and Render will detect `render.yaml`.

Use a plan with at least **2 GB RAM**: Whisper and PyTorch are memory-intensive. Uploaded and generated media are stored on the service filesystem, so they are temporary on platforms with ephemeral storage. Use object storage before deploying a public or production service.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `PORT` | `5000` locally / `10000` in Docker | HTTP port |
| `MAX_UPLOAD_MB` | `200` | Maximum video upload size |
| `FFMPEG_BIN` | unset | Windows folder containing `ffmpeg.exe` |
| `FLASK_DEBUG` | `false` | Enable only for local debugging |

## Notes

- The first startup downloads the Whisper `tiny` model (~39 MB).
- Process only videos you own or have permission to download and translate, and follow the source platform's terms.
- Do not commit `.env`, cookies, or user-uploaded media. The `.gitignore` already excludes them.
