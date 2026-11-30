<p align="center">
  <img src="frontend/public/brand/tubeaifolw-logo.png" alt="TubeAiFolw Logo" width="128" />
</p>

<h1 align="center">TubeAiFolw</h1>

<p align="center">
  面向 YouTube、Faceless 与长视频创作者的本地优先 AI 生产工作流
</p>

<p align="center"><strong>简体中文</strong> · <a href="README_EN.md">English</a></p>

> [!IMPORTANT]
> TubeAiFolw 正处于积极开发阶段。目前以 Vue 3 Web UI + FastAPI 本地引擎运行，尚未接入 Tauri/Electron 桌面壳，也尚未发布正式安装包。

---

## 当前功能

TubeAiFolw 在本机管理任务、配置和归档文件。本地模型生成配音和字幕，云端 ComfyUI 生成图片与视频，本地 FFmpeg 合并成片。

| 菜单 | 用途 |
| --- | --- |
| 配音生成 | 保存分段逐字稿和音色，提交配音任务，下载完整 WAV、分段音频或两种 SRT |
| 分镜管理 | 导入 Excel 分镜，编辑提示词和参考图，单镜或批量生成并下载合并 MP4，可为整片上传旁白 |
| 云 GPU 平台 | 查询、手动或定时启停优云智算实例，管理 ComfyUI 连接和图片及视频工作流 |
| 音色中心 | 管理音色、参考音频、参考文本及配音引擎 |
| 标准提示词 | 编辑配音页可复制的逐字稿分段提示词 |
| 系统设置 | 管理工作目录、清理计划、云端连接、配音环境和诊断 |

旧项目流水线、风格中心和 Premiere 工程导出已退役。历史文件和迁移链留存。Schema v43 已从运行库移除停用表，历史记录保存在升级前的 SQLite 备份中。[当前架构与兼容边界](docs/architecture/cloud-first-refactor.md)

## 环境

Windows 10 / 11 优先支持。基础启动需要 Python 3.12+ 与 Node.js / npm。本地配音还需要所选引擎的 Python 环境、模型和 FFmpeg / ffprobe。引擎路径可在系统设置填写，音频工具可在系统诊断中检查。云 GPU 按需配置自己的凭证，Windows 上通过 DPAPI 加密保存。

## Windows 快速启动

在仓库根目录双击 `Start_TubeAIFlow.bat`。首次启动会创建 `backend/.venv`、安装基础依赖、启动本地服务并打开浏览器。后续启动通过依赖指纹跳过未变化的安装步骤。

```powershell
# 启动
.\Start_TubeAIFlow.bat

# 重启 / 停止
.\Start_TubeAIFlow.bat --restart
.\Start_TubeAIFlow.bat --stop

# 只读环境检查 / 修复依赖
.\Start_TubeAIFlow.bat --check
.\Start_TubeAIFlow.bat --repair
```

也可以双击 `Restart_TubeAIFlow.bat`。兼容入口的共享逻辑位于 `scripts/Launch_TubeAiFolw.ps1`。

本地地址：

- 前端：<http://127.0.0.1:5173>
- 后端健康检查：<http://127.0.0.1:18080/api/health>
- FastAPI 文档：<http://127.0.0.1:18080/docs>

如果默认后端端口被占用，启动器会选择可用端口并配置前端。

创建桌面快捷方式：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/Create_DesktopShortcut.ps1
```

移动仓库后请重新运行此命令。

## macOS 双击启动（基础 Web 环境）

双击仓库根目录的 `Start_TubeAiFolw_Mac.command`。需要 Python 3.12+ 和 Node.js / npm；启动器会查找 Homebrew 路径，创建独立的 `backend/.venv-mac`，只安装 `requirements-core.txt`，并使用 `npm ci` 安装前端依赖。首次启动需要联网，后续按依赖指纹跳过安装。

前后端就绪后自动打开 <http://127.0.0.1:5173>。保持终端窗口打开，按 `Control+C` 停止本次启动的服务。重复双击会打开浏览器，不重复启动。日志位于 `runtime/mac/backend.log` 和 `runtime/mac/frontend.log`。5173 或 18080 被其他服务占用时会提示退出，不终止其他进程。

只检查环境：

```bash
./Start_TubeAiFolw_Mac.command --check
```

如果文件失去执行权限，执行 `chmod +x Start_TubeAiFolw_Mac.command`。FFmpeg / ffprobe 需自行安装（例如 `brew install ffmpeg`）。这只是基础 Web 启动入口，并不代表完整 macOS 生产支持：API 密钥保存仍依赖 Windows DPAPI，本地 TTS 默认使用 Windows / CUDA 环境，本地配音兼容性需要按引擎单独验证。

## 手动开发启动

### Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-core.txt
python -m app.run
```

依赖文件：

- `requirements-core.txt`：本地引擎和云 Provider 的基础依赖。
- `requirements-tts.txt`：本地 TTS 集成。
- `requirements-local-ai-cu128.txt`：本地 CUDA AI 依赖。
- `requirements.txt`：完整 Windows 本地 AI 环境。
- `requirements-dev.txt`：测试和静态检查工具。

### Frontend

```powershell
cd frontend
npm install
npm run dev
```

## Voice Profile 与独立配音生成

音色中心支持 WAV、MP3、FLAC、M4A 等常见参考音频。参考文本应尽可能准确对应音频实际内容：

- **Qwen3-TTS**：提供准确参考文本时克隆效果通常更好；缺失时使用仅 Speaker Embedding 模式。
- **CosyVoice**：Zero-shot 克隆需要准确的参考音频逐字稿。
- **IndexTTS / MOSS-TTS**：使用各自隔离的本地环境。

Windows 配音服务和独立 TTS WebUI 会识别以下项目内运行时。每套运行时包含 `engine/` 引擎源码和 `python/python.exe` 及其依赖。`runtimes/` 由本机或安装包提供，Git 忽略该目录。配音服务优先采用完整的项目内运行时，系统设置中手动指定的非默认路径仍可使用。

| 引擎 | 运行时目录 |
| --- | --- |
| IndexTTS | `runtimes/index-tts/` |
| MOSS-TTS | `runtimes/moss-tts/` |
| CosyVoice | `runtimes/cosyvoice/` |
| Qwen3-TTS | `runtimes/qwen3-tts/` |

四个 TTS 引擎统一从项目的 `models/` 目录加载模型权重和 Tokenizer。系统设置中的模型路径为只读，模型文件保存在本机，随项目迁移时需要一并复制。

**配音生成**页面的使用步骤如下。

1. 在「音色中心」上传参考音频并保存音色。
2. 在「配音生成 → 新建视频计划」填写视频标题、选择参考音色并粘贴逐字稿。每个非空行生成一段。可预览分段和指定输出文件名，留空时使用视频标题。
3. 点击「保存计划」，在「提交配音」确认已选计划、音色和输出文件名，再点击「生成配音」。
4. 在「生成记录」查看进度。任务完成后可试听或下载完整 WAV 和分段 WAV，也可按需生成两种 SRT。

新配音任务使用 10 位内部 ID，历史 ID 仍可读取。可在「生成记录」复制任务 ID，或用以下格式搜索日志。

```text
[task_id=<任务 ID>]
```

新任务默认保存到以下目录。SRT 在用户请求生成后写入，历史产物沿用已有路径。

```text
backend/workspace/voice_generations/{输出文件名去掉扩展名}__{task_id}/
  输出文件.txt
  输出文件.wav
  输出文件.original.srt
  输出文件.spoken.srt
  segments/
    输出文件_0001.wav
    输出文件_0002.wav
  segments.json
  logs/
```

## 本地字幕强制对齐

在仓库根目录执行以下命令安装运行依赖，再重启后端。模型从 `models/Qwen3-ForcedAligner-0.6B` 读取，音频与逐字稿在本地处理。

```powershell
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-alignment.txt
```

- 在已完成的配音任务上，选择「按原始分段」或「按口播拆分」。SRT 会保存到完整 WAV 所在目录并触发浏览器下载。
- 「按原始分段」保留原稿的非空行，每行一条字幕。「按口播拆分」按原稿的句号、逗号、顿号等断句，并去除导出正文中的标点。两种方式均使用模型给出的时间戳。
- 已生成的长配音使用逐段 WAV 对齐，每段最长 5 分钟。

## 开发验证

在 `backend` 执行 `python -m pytest -q`。在 `frontend` 执行 `npm test` 和 `npm run build`。后端也包含历史 SQLite 迁移测试。

### Windows 浏览器回归

浏览器回归需要 Node.js 20 或更高版本。准备一份可用于测试的短 WAV 参考音频、可用的 Qwen3-TTS 运行环境与模型、字幕对齐依赖和模型，以及 FFmpeg / ffprobe。路径相对于 `frontend` 解析，也可传入绝对路径。

```powershell
cd frontend
npm ci
npx playwright install chromium
npm run test:e2e -- "D:\test-audio\reference.wav"
```

测试会启动独立的本地引擎和浏览器，用页面操作创建音色、保存计划、提交两段配音，并校验完整 WAV、分段 WAV 和两种 SRT 的下载及刷新后的任务记录。测试数据库、产物、下载文件和后端日志保存在 `backend/.test-tmp/browser-voice-*/`。也可用环境变量 `TUBEAIFOLW_E2E_BROWSER` 指定已安装的 Chrome 或其他 Chromium 浏览器，用 `TUBEAIFOLW_E2E_PYTHON` 指定后端 Python。

默认工作目录为 `backend/workspace`。备份时应同时保留 SQLite 数据、工作目录与 Windows 凭证所依赖的用户环境。优云智算连接和启停说明见 [云 GPU 平台文档](docs/providers/compshare-control-plane.md)。
