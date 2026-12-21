<p align="center"><img src="frontend/public/brand/tubeaifolw-logo.png" alt="TubeAiFolw logo" width="96"></p>
<h1 align="center">TubeAiFolw</h1>
<p align="center">A local-first AI production workflow for YouTube, faceless, and long-form video creators</p>
<p align="center"><a href="README.md">简体中文</a> · <strong>English</strong></p>

TubeAiFolw brings segmented narration, subtitles, Excel storyboards, and shot generation into a workflow with persistent tasks and progress tracking. Local models generate narration and align subtitles. Your cloud ComfyUI instance generates images and video, and local FFmpeg assembles the final MP4.

The current version runs a Vue 3 interface in your browser alongside a local FastAPI service. Windows 10 and 11 are the primary platforms.

## Screenshots

These screenshots show the current application with demo data.

### Voice Generation

Track queued and running jobs, preview narration, and download WAV and SRT files.

![Voice Generation showing queued, running, and completed narration jobs](docs/screenshots/voice-generation.png)

### Storyboard Workspace

Review shot timing, edit image and video prompts, preview outputs, and manage reference assets.

![Storyboard Workspace with the shot list, prompt fields, and generation preview](docs/screenshots/storyboard-workspace.png)

### Voice Center

Manage reference audio and transcripts and filter voice profiles by engine or language.

![Voice Center showing voice profiles, engines, languages, and audio controls](docs/screenshots/voice-center.png)

## Quick start on Windows

Install **Python 3.12+** and **Node.js / npm**, then double-click [Start_TubeAIFlow.bat](Start_TubeAIFlow.bat) in the repository root. The first launch downloads core dependencies and opens the browser when the local services are ready. Prepare the model files and engine environments for the features you use.

```powershell
.\Start_TubeAIFlow.bat
.\Start_TubeAIFlow.bat --check
.\Start_TubeAIFlow.bat --repair
.\Start_TubeAIFlow.bat --restart
.\Start_TubeAIFlow.bat --stop
```

- Default frontend [127.0.0.1:5173](http://127.0.0.1:5173)
- Default backend API docs [127.0.0.1:18080/docs](http://127.0.0.1:18080/docs), with a health check at `/api/health`. The launcher selects a free backend port if needed.
- On macOS, [Start_TubeAiFolw_Mac.command](Start_TubeAiFolw_Mac.command) launches the basic web interface. TTS runtimes and cloud credential support depend on the platform.

## Production workflow

### Local narration and subtitles

1. In Voice Center, upload reference audio and choose a language and engine. CosyVoice requires a transcript matching the reference audio.
2. In Voice Generation, create a video plan, select a voice, and paste the script. Each nonempty line becomes one segment. You can edit the segmentation prompt in Standard Prompts.
3. Submit the plan to the queue. Preview or download the full WAV from the completed task and access individual segments in its details.
4. With local alignment configured, completed jobs automatically generate a spoken SRT. Cue breaks follow the script punctuation and the exported text omits it. The WAV remains available if alignment fails.

Supported engines include **IndexTTS, MOSS-TTS, CosyVoice, and Qwen3-TTS**. The app reads model weights and tokenizers from `models/`. Configure each engine's source and Python environment in System Settings or place them in the corresponding `runtimes/` subdirectory. Audio processing uses FFmpeg and ffprobe.

Subtitle alignment uses the local model at `models/Qwen3-ForcedAligner-0.6B`. Prepare the model separately, install the alignment dependencies from the repository root, and restart the service.

Cantonese CosyVoice narration also requires the local model at `models/Qwen3-ASR-0.6B`. It checks each audio chunk against its synthesis text. Chunks that need review are saved for listening, and task details show the expected text and the transcription. Both models use the same dependency file.

```powershell
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-alignment.txt
```

### Publishing kit and thumbnail

Configure a local CLI and a UTF-8 style bible in Channels. Import the [example bundle](docs/architecture/publishing/quiet-citadel.json) without replacing existing prompts and enable both templates. Open the publishing panel from a completed voice task or upload a UTF-8 SRT (up to 10 MB) from Channels. Review and save edits to the JSON kit before confirming the thumbnail. The CLI needs image generation and file output support. Check uncertain runs before retrying to avoid duplicate charges. Archives live under `publishing/` in the workspace. Your CLI may send inputs to its model provider. YouTube upload remains manual.

### Storyboards, cloud generation, and MP4 output

1. Prepare a workbook with the [Excel storyboard template](outputs/srt-storyboard-v1/TubeAiFolw_SRT分镜生产模板_v1.xlsx), then upload, preview, and import it in Storyboards.
2. Review shot timing, subtitles, and reference assets. Edit the image, video, and negative prompts as needed.
3. In System Settings → Cloud GPU, save the default ComfyUI connection and the API-format workflows you need. Use the built-in SSH connection or an existing local tunnel. The CompShare integration supports manual and one-time scheduled power actions. [ComfyUI connection guide (Chinese)](docs/providers/comfyui-ssh.md) · [CompShare setup (Chinese)](docs/providers/compshare-control-plane.md)
4. Generate individual shots or run a batch. Batches prepare reference assets and archive images before generating videos and assembling the MP4 locally. You can pause and resume a batch or supply a full narration track for a batch that covers the entire storyboard.

## Data and development

The default workspace is `backend/workspace/`. Each narration task keeps its transcript, full WAV, audio segments, and SRT together. Each storyboard keeps its source Excel workbook, reference assets, shot media, and batch outputs together. Back up the SQLite database alongside the workspace. Windows uses DPAPI to encrypt cloud credentials.

The frontend uses Vue 3, TypeScript, and Vite. The local engine uses FastAPI, SQLite, and FFmpeg. Run `python -m pytest -q` in `backend/` and `npm test` and `npm run build` in `frontend/`. Backend test dependencies are listed in [requirements-dev.txt](backend/requirements-dev.txt), and [AGENTS.md](AGENTS.md) describes the current project scope.
