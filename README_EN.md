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

The legacy project pipeline, style center, and Premiere project export are retired. Historical files and migration support remain available. Schema v43 removed retired tables from the active database, with older records retained in the pre-upgrade SQLite backup. [Current architecture and compatibility (Chinese)](docs/architecture/cloud-first-refactor.md)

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
- `requirements-tts.txt`: local TTS integrations.
- `requirements-alignment.txt`: optional local subtitle alignment dependencies.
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

1. Add a voice profile with reference audio in Voice Center.
2. In Voice Generation, enter a video title, select the voice profile, and paste the transcript. Each nonblank line becomes one segment. The output filename defaults to the video title.
3. Save the plan. In the submission panel, confirm the saved plan, voice profile, and filename, then start generation.
4. Track the job in the generation history. Completed jobs offer playback and downloads for the full WAV and individual segments.

New voice jobs use a 10-character internal ID. The default output directory is `backend/workspace/voice_generations/{output-stem}__{task-id}/`. It contains the original transcript, the merged WAV, individual WAVs under `segments/`, `segments.json`, and logs. Older jobs retain their existing IDs and paths.

### Local subtitle alignment

From the repository root, install the optional alignment dependencies and restart the backend.

```powershell
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-alignment.txt
```

The model is loaded from `models/Qwen3-ForcedAligner-0.6B`. On a completed job, choose original segmentation for one cue per nonblank transcript line, or spoken segmentation to split at punctuation and omit punctuation from the cue text. The browser downloads the SRT and the engine saves a copy alongside the full WAV.

## Validation

Run `python -m pytest -q` in `backend`, and `npm test` plus `npm run build` in `frontend`.

### Windows browser regression

The browser test requires Node.js 20 or later. Prepare a short WAV recording suitable for testing, a working Qwen3-TTS runtime and model, the subtitle alignment dependencies and model, and FFmpeg / ffprobe. The reference path can be absolute or relative to `frontend`.

```powershell
cd frontend
npm ci
npx playwright install chromium
npm run test:e2e -- "D:\test-audio\reference.wav"
```

The test starts an isolated local engine and browser. It creates a voice profile and plan through the UI, generates two voice segments, verifies the merged and individual WAV and both SRT downloads, and checks job history after reload. The test database, outputs, downloads, and logs are saved under `backend/.test-tmp/browser-voice-*/`. Set `TUBEAIFOLW_E2E_BROWSER` to use an installed Chromium browser, or `TUBEAIFOLW_E2E_PYTHON` to select a backend Python executable.

Back up the SQLite database and workspace together. [CompShare configuration (Chinese)](docs/providers/compshare-control-plane.md)
