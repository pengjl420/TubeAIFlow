# 云端配音的独立 ComfyUI 环境

云端配音验收使用独立目录 `/root/tubeaifolw-narration`，通过 SSH 转发访问远端 `127.0.0.1:8191`。现有图视频服务继续使用自己的 Python 环境和端口。配音的输入、输出、临时文件、用户目录和下载缓存由独立进程管理。已上传的模型从 `/root/ComfyUI/models/TTS` 读取。

## 部署文件

- `comfy/` 保存独立的 ComfyUI 源码快照。
- 将 `scripts/cloud_narration/nodes.py` 部署为 `state/custom_nodes/TubeAiFolwNarration/__init__.py`。
- 将 `scripts/cloud_narration/align.py` 复制到 `runners/`。从 `backend/app/integrations/tts/` 同时复制 `index_tts_runner.py`、`cosyvoice_runner.py`、`runner_io.py` 和 `cantonese_qc.py` 到该目录。
- 将 `scripts/cloud_narration/launch.sh` 复制到独立实例根目录。
- `env/comfy`、`env/index`、`env/cosyvoice` 和 `env/align` 分别提供自己的 `bin/python`。ComfyUI 环境需要 SoundFile，对齐环境使用 `qwen-asr==0.0.6` 和 SoundFile。IndexTTS 及 CosyVoice 源码和依赖分别与当前权重匹配，源码目录为 `engines/index` 和 `engines/cosyvoice`。

用 `bash launch.sh` 启动时，CUDA 对该进程及其子进程不可见。CPU 推理同样会占用宿主机资源，安排在验收窗口执行。多 GPU 主机可将已分配给配音的显卡 UUID 传入 `NARRATION_GPU_UUID`，再用 `bash launch.sh --dedicated-gpu` 启动。该入口拒绝在单卡主机启动 GPU 模式。

## 验收

1. 在「系统设置 → 云 GPU 平台」确认保存了目标实例的应用内 SSH 连接。
2. 打开「云 GPU 配音测试」，选择该 SSH 连接并点击「检测配音连接」。本地转发默认使用 18191，远端固定使用 8191。页面显示独立实例报告的设备和检测到部署文件的引擎。
3. 保持「要求实际使用 GPU」开启，分别用普通话 IndexTTS 和粤语 CosyVoice2 音色提交短稿。检查任务记录中的实际推理设备、稿件、WAV 试听和下载。粤语音色需要参考原稿。
4. 「同时生成 SRT」默认开启。同一次任务生成 WAV 后使用云端强制对齐，本地按原稿标点断句并归档 SRT。测试记录提供两个下载入口和对齐时间戳。对齐失败时仍可试听和下载 WAV。
5. 检查应用重启后能继续查询已提交任务，再检查图视频服务仍能从原端口和原队列处理已有任务。

测试记录、参考音频快照和归档后的 WAV、SRT 保存于本地工作目录的 `cloud-tts-tests`。云端参考音频写入独立实例的输入目录，WAV 写入输出目录。两处文件供测试复核，由实例和工作目录的管理者按需清理。正式配音仍使用本地队列。测试页的粤语内容通过试听复核，强制对齐提供时间戳。
