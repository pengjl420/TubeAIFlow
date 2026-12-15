# TubeAiFolw 桌面端

桌面端使用 Tauri 2，支持 Windows 10/11 和 macOS。开发模式使用仓库中的后端。发布包包含 Python 3.12、后端应用和 `backend/requirements-core.txt` 中的基础依赖。

## 构建环境

需要 Node.js 22、Rust stable、uv 和 Tauri CLI 2。Windows 需要 MSVC C++ 构建工具和 WebView2，macOS 需要 Xcode 命令行工具。在仓库根目录执行以下命令。

```sh
npm ci --prefix frontend
npm install --global "@tauri-apps/cli@2.13.1"
cd desktop-tauri/src-tauri
```

## 本地开发

先用项目启动脚本准备后端虚拟环境，关闭已启动的前后端服务，再从上述目录执行 `tauri dev`。默认解释器为 Windows 的 `backend/.venv/Scripts/python.exe` 或 macOS 的 `backend/.venv-mac/bin/python`。如需覆盖，使用绝对路径设置 `TUBE_BACKEND_DIR` 和 `TUBE_PYTHON`。开发模式会使用仓库内的工作目录及数据库。

## 打包和检查

macOS Apple Silicon 和 Windows x64 原生构建会随引擎打包 FFmpeg、ffprobe、yt-dlp 和 Deno。首次在新机器上构建前，在仓库根目录运行 `python3 desktop-tauri/media_tools.py`（Windows 使用 `python`），或复制已准备好的 `desktop-tauri/media-tools/cache/`。下载脚本根据 [版本清单](media-tools.json) 校验 SHA-256，并在 `media-tools/macos-arm64/` 和 `media-tools/windows-x64/` 解压可执行文件。整个 `media-tools/` 目录由 Git 忽略。

构建直接读取缓存，重新校验并解压本机版本到 `engine/media-tools/`，检查四个工具的版本命令。更新工具时同步更新清单并移走旧缓存。其他架构仍需自行配置工具。发布前请核对第三方许可、源码分发、签名和公证要求。

以下命令在 `desktop-tauri/src-tauri` 运行。首次构建需要联网获取 Rust 依赖、uv 管理的 Python 和依赖包。构建会自动执行前端构建及 `prepare_engine.py`，在临时目录验证依赖和新库初始化后替换生成的 `engine/`。请勿在该目录中存放用户文件。

Windows 构建 NSIS 安装包，检查构建目录中的引擎。

```powershell
tauri build --bundles nsis
python ../check_engine.py target/release/engine
```

macOS 构建应用包，检查包内的引擎。需要磁盘映像时可用 `tauri build --bundles app,dmg`。

```sh
tauri build --bundles app
python3 ../check_engine.py target/release/bundle/macos/TubeAiFolw.app/Contents/Resources/engine
```

检查脚本使用临时数据库和本机随机端口，验证健康响应、桌面来源、令牌权限、日志和退出状态。安装器实际安装、图形界面、签名和公证仍需单独验收。

## 运行时

应用为每次启动分别生成 API 令牌和媒体令牌。确认本次启动的引擎就绪后才打开窗口。退出时先通知引擎停止任务，超过 35 秒再强制结束子进程。

正式包将数据库、启动日志和默认输出放在应用本地数据目录的 `workspace/` 下。启动失败时查看 `workspace/logs/desktop-startup.log`。

- Windows 使用 `%LOCALAPPDATA%\com.tubeaifolw.desktop`。
- macOS 使用 `~/Library/Application Support/com.tubeaifolw.desktop`。

模型和独立配音环境分别使用数据目录下的 `models/`、`runtimes/`。发布包不含模型、配音环境和可选字幕对齐依赖。按需另行安装和配置。
