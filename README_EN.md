<p align="center">
  <img src="frontend/public/brand/tubeaifolw-logo.png" alt="TubeAiFolw Logo" width="128" />
</p>

<h1 align="center">TubeAiFolw</h1>

<p align="center">
  A local-first AI production workflow for YouTube, faceless, and long-form video creators
</p>

<p align="center"><a href="README.md">简体中文</a> · <strong>English</strong></p>

> [!IMPORTANT]
> TubeAiFolw is under active development. It currently runs as a Vue 3 web UI backed by a local FastAPI engine. A desktop shell and production installer are not available yet.

## Current modules

| Module | Purpose |
| --- | --- |
| Voice Generation | Save a segmented transcript, queue local TTS, and download WAV, audio segments, or either SRT format |
| Storyboards | Import Excel shot books, edit prompts and references, generate shot media, and merge an MP4 with optional narration |
| Cloud GPU | Manage CompShare instances and power schedules, ComfyUI connections, and image and video workflows |
| Voice Center | Manage voice profiles, reference audio, and engine settings |
| Standard Prompts | Edit the transcript segmentation prompt used by Voice Generation |
| System Settings | Manage storage, cleanup, cloud connections, local TTS paths, and diagnostics |

The legacy project pipeline, style center, and Premiere project export are retired. Historical project files, SQLite records, and migrations are retained. [Current architecture and compatibility (Chinese)](docs/architecture/cloud-first-refactor.md)

## Requirements

The control plane runs locally with Python 3.12+ and Node.js / npm. Local TTS also needs a configured model environment and FFmpeg / ffprobe. Cloud features use your own provider credentials, stored with Windows DPAPI.

## Quick start on Windows

Double-click `Start_TubeAIFlow.bat` in the repository root. The first run creates `backend/.venv`, installs core dependencies, starts both services, and opens the browser. Later runs skip unchanged installation steps.

```powershell
# Start
.\Start_TubeAIFlow.bat

# Restart / stop
.\Start_TubeAIFlow.bat --restart
.\Start_TubeAIFlow.bat --stop

# Read-only check / repair dependencies
.\Start_TubeAIFlow.bat --check
.\Start_TubeAIFlow.bat --repair
```

`Restart_TubeAIFlow.bat` is also available. Shared launcher logic lives in `scripts/Launch_TubeAiFolw.ps1`.

Local URLs:

- Frontend: <http://127.0.0.1:5173>
- Backend health: <http://127.0.0.1:18080/api/health>
- FastAPI documentation: <http://127.0.0.1:18080/docs>

If the default backend port is unavailable, the launcher selects an open port and configures the frontend.

Create a desktop shortcut:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/Create_DesktopShortcut.ps1
```

Run the command again after moving the repository.

## Manual development setup

### Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-core.txt
python -m app.run
```

Dependency groups:

- `requirements-core.txt`: engine and cloud-provider fundamentals.
- `requirements-tts-asr.txt`: TTS and ASR integrations.
- `requirements-local-ai-cu128.txt`: local CUDA AI dependencies.
- `requirements.txt`: complete Windows local-AI environment.
- `requirements-dev.txt`: tests and static analysis.

### Frontend

```powershell
cd frontend
npm install
npm run dev
```

## Voice generation

Add a voice profile with reference audio in Voice Center. In Voice Generation, select the profile, enter an output filename, and paste one intended segment per line. Jobs can be paused and resumed. Completed WAV files and segments are available from the task history.

## Validation

Run `python -m pytest -q` in `backend`, and `npm test` plus `npm run build` in `frontend`. Back up the SQLite database and workspace together. [CompShare configuration (Chinese)](docs/providers/compshare-control-plane.md)
