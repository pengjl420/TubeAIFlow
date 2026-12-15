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
2. 在「配音生成」新建视频计划，选择音色并粘贴逐字稿。中文自动分段，英文可自动分段或每个非空行对应一段。应用不会因逐字稿或单段的字符数、单词数拒绝配音。「标准提示词」可编辑逐字稿分段提示词。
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

### 长视频合并

批次下载完成后自动检查镜头。全批满足直拼要求且工作盘支持硬链接时，直接复制视频流，发布前完整解码校验一次，长视频校验需要额外时间。其他情况逐镜使用 CPU 转码，无需独显。新建批次可勾选「降低本地转码 CPU 占用」，转码速度可能下降。默认由 x264 自动选择编码线程数，低 CPU 模式使用 2 个编码线程。批次详情显示进度、实际合并方式和转码原因。部分 FFprobe 版本无法确认逐行扫描时会自动使用兼容转码。

重新合并失败后，若原成片仍在归档目录，可在批次详情选择「下载上次成片」。导出器会在封装前后核对转码缓存的文件身份和 SHA256。请勿将成片、归档子目录或缓存目录改为符号链接或目录联接，以免合并、下载或清理被拒绝。

删除分镜文档或终止相关批次并删除镜头时，系统保留原素材和成片，尝试清理对应的导出缓存。若文件被占用或磁盘离线，系统会保留待清理记录。恢复磁盘连接或解除占用后，在「分镜管理」选择「重试清理」，无需恢复已删除的文档。

导出时请勿替换镜头或旁白。检测到素材变化后，本次合并会停止，原成片保留。确认素材后可重试。FFmpeg 连续 5 分钟没有处理进度且没有输出文件写入变化时，会停止当前合并并保留有效缓存。成片发布成功后，临时文件清理失败不会改变成功状态，可在批次详情中再次清理。

直拼遇到空间或单文件限制时，会在剩余空间允许的情况下尝试转码。转码时逐镜检查可用空间，预测不足会在详情中提示。预测仅用于预警。实际可用空间不足以容纳已知成片数据及安全余量时，任务会停止并保留有效缓存，释放空间后可重试。FFprobe 视频包检查连续 60 秒无响应时会停止并提示重试。重新合并时可调整低 CPU 选项，变更后进入转码流程时会先清理参数不匹配的镜头缓存，再重新转码。中断后重试会清除该批次未完成的临时视频。合并失败后请保留工作目录中的隐藏 `.merge-*` 缓存，修复问题后重试合并，已验证的转码镜头可复用。成功后自动清理该批缓存。可在批次详情的「重试合并」或「重新合并」中查看并清理转码缓存和中断残留的临时文件，清理后重试需要重新转码，原素材与成片保留。清理期间同一批次暂时无法重试。若归档路径异常，仍可查看历史详情，缓存大小可能暂不显示。超过 4 GiB 的成片请使用支持大文件的磁盘。详见[导出方案及实测范围](docs/ffmpeg-export-plan.md)。

默认工作目录为 `backend/workspace/`。配音的逐字稿、完整 WAV、分段音频和口播 SRT 归到同一个任务目录。分镜的源 Excel、参考资产、镜头媒体与批次产物归到计划目录。备份时一并保留 SQLite 数据库和工作目录。Windows 上的云端凭证由 DPAPI 加密保存。

前端使用 Vue 3、TypeScript 和 Vite，本地引擎使用 FastAPI、SQLite 和 FFmpeg。开发验证可在 `backend/` 执行 `python -m pytest -q`，在 `frontend/` 执行 `npm test` 和 `npm run build`。后端测试依赖见 [requirements-dev.txt](backend/requirements-dev.txt)，项目当前范围见 [AGENTS.md](AGENTS.md)。
