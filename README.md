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

TubeAiFolw 使用本地控制端管理任务、配置与下载后的产物。当前配音由本地模型执行，风格优化和图片推理由云端 API 执行。

| 菜单 | 用途 |
| --- | --- |
| 配音生成 | 提交逐字稿，暂停或恢复任务，下载 WAV，配音完成后按需生成 SRT |
| 字幕对齐测试 | 上传音频和逐字稿，分别测试两种强制对齐字幕并下载 SRT |
| 云 GPU 平台 | 查询优云智算实例并手动开关机 |
| 风格中心 | 管理风格版本、生成 DeepSeek 优化建议、用 Seedream Flash 测试出图和审核资产 |
| 音色中心 | 管理音色、参考音频、参考文本及配音引擎 |
| 系统设置 | 管理工作目录、清理计划、云端凭证、配音环境和诊断 |

项目与批量生产已退出主应用，历史工程和 SQLite 数据保留。云 GPU 页面当前提供实例管理，远程推理 Worker、自动 GPU 调度和云端配音待接入。[架构分析与迁移路线](docs/architecture/cloud-first-refactor.md)

## 环境

Windows 10 / 11 优先支持。基础启动需要 Python 3.12+ 与 Node.js / npm。本地配音还需要所选引擎的 Python 环境、模型和 FFmpeg / ffprobe。引擎路径可在系统设置填写，音频工具可在系统诊断中检查。云 GPU、Seedream 和 DeepSeek 按需配置自己的凭证，Windows 上通过 DPAPI 加密保存。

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
- **IndexTTS / MOSS-TTS**：使用各自隔离的本地环境，路径在系统设置中配置。

**配音生成**页面的使用步骤如下。

1. 选择 Voice Profile。
2. 输入输出 WAV 文件名。
3. 每行粘贴一个期望的 TTS 段落。
4. 提交任务并等待逐段生成与合并。
5. 下载完整 WAV 或任意分段 WAV。

每个任务拥有 32 位十六进制 UUID。可在生成历史复制 ID，或使用以下格式搜索日志：

```text
[task_id=<任务 ID>]
```

默认产物结构：

```text
backend/workspace/voice_generations/{task_id}/
  输出文件.wav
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
- 独立「字幕对齐测试」页面可上传单个音频并粘贴对应的原稿，分别生成、预览和下载两种结果。测试音频最长 5 分钟、最大 100 MB。已生成的长配音使用逐段 WAV 对齐，每段最长 5 分钟。

## 开发验证

在 `backend` 执行 `python -m pytest -q`。在 `frontend` 执行 `npm test` 和 `npm run build`。旧项目服务的兼容测试仍可独立执行。

默认工作目录为 `backend/workspace`。备份时应同时保留 SQLite 数据、工作目录与 Windows 凭证所依赖的用户环境。优云智算连接和启停说明见 [云 GPU 平台文档](docs/providers/compshare-control-plane.md)。
