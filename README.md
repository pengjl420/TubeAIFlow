<p align="center"><img src="frontend/public/brand/tubeaifolw-logo.png" alt="TubeAiFolw 标志" width="96"></p>
<h1 align="center">TubeAiFolw</h1>
<p align="center">面向 YouTube、Faceless 与长视频创作者的本地优先 AI 生产工作流</p>
<p align="center"><strong>简体中文</strong> · <a href="README_EN.md">English</a></p>

TubeAiFolw 将分段配音、口播字幕、Excel 分镜和镜头生成组织为可追踪、可恢复的工作流。任务、配置和产物在本机管理，配音与字幕默认使用本地模型，图片与视频交给用户配置的云端 ComfyUI，成片由本地 FFmpeg 合并。

当前版本通过浏览器访问本地 Vue 3 界面和 FastAPI 服务，优先支持 Windows 10 / 11。

## 项目截图

以下截图来自当前应用界面，使用演示数据。

### 配音生成

新建和已有计划共用「TTS 执行位置」，默认本地配音，浏览器会记住上次选择。云 GPU 配音需要英文 Qwen3-TTS 音色和默认云连接。任务列表显示实际执行位置，重试沿用原任务的执行位置。

按任务查看排队与分段进度，试听并下载完整配音和口播 SRT。

![配音生成页面，展示排队中、生成中和已完成的任务卡片](docs/screenshots/voice-generation.png)

### 分镜工作台

按镜头查看时间范围，编辑图片与视频提示词，切换预览并管理参考资产。

![分镜工作台，左侧为镜头列表，中间为提示词表单，右侧为生成与预览区](docs/screenshots/storyboard-workspace.png)

### 音色中心

管理参考音频和参考文本，按引擎和语言筛选音色。

![音色中心，展示音色、引擎、语言、参考文本和试听控件](docs/screenshots/voice-center.png)

## Windows 快速启动

安装 **Python 3.12+** 和 **Node.js / npm**，然后在仓库根目录双击 [Start_TubeAIFlow.bat](Start_TubeAIFlow.bat)。首次启动需联网安装基础依赖，完成后自动打开浏览器。模型和引擎运行环境按需单独准备。

```powershell
.\Start_TubeAIFlow.bat
.\Start_TubeAIFlow.bat --check
.\Start_TubeAIFlow.bat --repair
.\Start_TubeAIFlow.bat --restart
.\Start_TubeAIFlow.bat --stop
```

- 前端默认地址 [127.0.0.1:5173](http://127.0.0.1:5173)
- 后端默认地址 [127.0.0.1:18080/docs](http://127.0.0.1:18080/docs)，健康检查在 `/api/health`。默认后端端口被占用时，启动器会选择可用端口。
- macOS 可通过 [Start_TubeAiFolw_Mac.command](Start_TubeAiFolw_Mac.command) 启动。环境检查、工具安装、云端配音、分镜生产和服务启停见 [macOS 生产指南](docs/macos-production.md)。

## 生产流程

### 本地配音与字幕

1. 在「音色中心」上传参考音频，选择语言和引擎。CosyVoice 需要与参考音频对应的逐字稿。
2. 在「配音生成」新建视频计划，选择音色并粘贴逐字稿。每个非空行对应一段。「标准提示词」可编辑逐字稿分段提示词。
3. 提交任务后，在生成记录中查看进度。完成后可试听或下载完整 WAV，并在任务详情中查看分段音频。
4. 配好本地对齐环境后，任务完成时会自动生成口播 SRT。字幕按原稿标点断句，导出正文去除标点。字幕生成失败时仍可下载 WAV。

配音支持 **IndexTTS、MOSS-TTS、CosyVoice 和 Qwen3-TTS**。模型权重与 Tokenizer 从仓库的 `models/` 读取。引擎源码和 Python 环境可在「系统设置 → 配音引擎」配置，或放在对应的 `runtimes/` 子目录。音频处理需要 FFmpeg / ffprobe。

口播字幕使用本地 `models/Qwen3-ForcedAligner-0.6B` 模型。另行准备模型，在仓库根目录安装对齐依赖，然后重启服务。

粤语 CosyVoice 配音还需要本地 `models/Qwen3-ASR-0.6B`。生成时逐块核对实际朗读和合成文本。未通过复核的句块会保留试听文件，任务详情会显示原文和转写差异。两个模型使用同一份依赖文件。

```powershell
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-alignment.txt
```

### 分镜、云端生成与成片

1. 用仓库中的 [Excel 分镜模板](outputs/srt-storyboard-v1/TubeAiFolw_SRT分镜生产模板_v1.xlsx) 准备分镜表。在「分镜管理」上传、预览并确认导入。
2. 在镜头工作台检查时间范围、字幕与参考资产，编辑图片、视频和负向提示词。
3. 在「系统设置 → 云 GPU 平台」保存默认 ComfyUI 生成连接和所需的 API 格式工作流。可使用应用内 SSH 或已有本地隧道。优云智算实例支持手动及单次定时启停。[ComfyUI 连接指南](docs/providers/comfyui-ssh.md) · [优云智算配置](docs/providers/compshare-control-plane.md)
   在「分镜管理」打开项目，点击标题下的「视频分辨率」，选择预设或输入自定义横屏宽高并保存。默认跟随工作流。[查看尺寸限制及工作流配置](docs/providers/comfyui-ssh.md#项目视频分辨率)
4. 按单镜或批量生成。批量流程先准备参考图并归档镜头图片，再生成视频，最后在本地按顺序合并 MP4。批次可暂停和继续，整片批次可上传完整旁白作为合并音轨。

## 数据与开发

默认工作目录为 `backend/workspace/`。配音的逐字稿、完整 WAV、分段音频和口播 SRT 归到同一个任务目录。分镜的源 Excel、参考资产、镜头媒体与批次产物归到计划目录。备份时一并保留 SQLite 数据库和工作目录。Windows 上的云端凭证由 DPAPI 加密保存。

前端使用 Vue 3、TypeScript 和 Vite，本地引擎使用 FastAPI、SQLite 和 FFmpeg。开发验证可在 `backend/` 执行 `python -m pytest -q`，在 `frontend/` 执行 `npm test` 和 `npm run build`。后端测试依赖见 [requirements-dev.txt](backend/requirements-dev.txt)，项目当前范围见 [AGENTS.md](AGENTS.md)。
