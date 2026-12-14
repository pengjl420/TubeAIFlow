# TubeAiFolw 在 macOS 上的生产流程

## 首次使用

1. 安装 Python 3.12、Node.js 和 npm，运行根目录的 `Check_TubeAiFolw_Mac.command` 检查环境。
2. 如缺少 FFmpeg、ffprobe、yt-dlp 或 Deno，可运行 `Install_Tools_TubeAiFolw_Mac.command`。它通过已有 Homebrew 安装缺失的工具。也可以在系统设置分别填写本地可执行文件的完整路径。下载工具仅在使用 YouTube 下载时需要。
3. 双击 `Start_TubeAiFolw_Mac.command`。首次启动会安装基础依赖。请保持终端窗口开启。服务使用本机 5173 和 18080 端口，日志在 `runtime/mac`。
4. 在「系统设置 → 诊断」重新检测 FFmpeg 和 ffprobe，在「下载工具」确认 yt-dlp 和 Deno 的版本。启动检查仅列出 PATH 中的工具，应用还会检查项目目录及手动设置。
5. 使用本机工作目录。Mac 遇到 Windows 盘符时会使用默认工作目录，原有绝对路径指向的媒体不会自动搬迁。跨机前请备份工作目录和数据库。Windows 凭证不能直接用于 Mac，需重新配置并允许访问登录钥匙串。

## 云端生产

- 在「系统设置 → 云 GPU 平台」配置实例、SSH 连接和默认 ComfyUI 连接。核对主机指纹，验证连接，保存图片及视频工作流。确认远端配音环境就绪。
- 添加英文 Qwen3-TTS 音色，新建配音时选择「云 GPU」。该入口沿用现有语言和引擎限制。检查生成的 WAV 和字幕，确认远端任务完成。
- 在分镜管理预览并导入 Excel，按需关联配音。先用一个镜头验证参考图、图片、视频和下载归档，再批量生成。合并沿用 libx264 逐镜帧数校验，VideoToolbox 检测结果仅供诊断。
- 长任务可从项目目录执行 `./Start_TubeAiFolw_Mac.command --keep-awake`。此选项在本次应用运行期间抑制空闲休眠，不能保证合盖或关机时运行。定时开关机依赖本机调度，离开前请确认云端实例状态。唤醒后检查任务状态，提交结果不明时先核对远端队列，避免重复计费。
- 停止及重启使用 `Stop_TubeAiFolw_Mac.command` 和 `Restart_TubeAiFolw_Mac.command`。从旧版首次切换时，在原启动窗口按 Control+C 退出后再启动新版。关闭本地应用不会关闭云端实例。

## 验收范围

Apple Silicon 上已验证隔离环境的应用启停、诊断和短片合并。云端接口与任务恢复采用自动化测试。上线前仍需在目标实例验证真实生成、断网与休眠恢复、长批次交付，并单独验证 YouTube 下载。Mac 本地模型的 MPS 推理不在本次范围内。
