# 云端配音的独立 ComfyUI 环境

云端配音验收使用独立目录 `/root/tubeaifolw-narration`，通过 SSH 转发访问远端 `127.0.0.1:8191`。现有图视频服务继续使用自己的 Python 环境和端口。配音的输入、输出、临时文件、用户目录和下载缓存由独立进程管理。已上传的模型从 `/root/ComfyUI/models/TTS` 读取。

## 部署文件

- `comfy/` 保存独立的 ComfyUI 源码快照。
- 将 `scripts/cloud_narration/nodes.py` 部署为 `state/custom_nodes/TubeAiFolwNarration/__init__.py`。
- 将 `scripts/cloud_narration/align.py` 复制到 `runners/`。从 `backend/app/integrations/tts/` 同时复制 `index_tts_runner.py`、`cosyvoice_runner.py`、`runner_io.py` 和 `cantonese_qc.py` 到该目录。
- 将 `scripts/cloud_narration/launch.sh` 复制到独立实例根目录。
- `env/comfy`、`env/index`、`env/cosyvoice` 和 `env/align` 分别提供自己的 `bin/python`。ComfyUI 环境需要 SoundFile，对齐环境使用 `qwen-asr==0.0.6` 和 SoundFile。IndexTTS 及 CosyVoice 源码和依赖分别与当前权重匹配，源码目录为 `engines/index` 和 `engines/cosyvoice`。
- 装有多套运行环境时，可在启动前将 `NARRATION_ENV_ROOT` 指向包含 `comfy`、`index`、`cosyvoice` 和 `align` 的绝对路径。ComfyUI、健康检查和推理节点会使用同一套目录，便于在验收环境和原环境间切换。

用 `bash launch.sh` 启动时，CUDA 对该进程及其子进程不可见。CPU 推理同样会占用宿主机资源，安排在验收窗口执行。多 GPU 主机可将已分配给配音的显卡 UUID 传入 `NARRATION_GPU_UUID`，再用 `bash launch.sh --dedicated-gpu` 启动。该入口拒绝在单卡主机启动 GPU 模式。

## 单卡共享调度

在「系统设置 → 云 GPU 平台 → GPU 实例与调度」将已保存的图视频 SSH 连接绑定到云平台实例和物理 GPU UUID。首次绑定时，可以先暂停分镜批次，等已提交的图视频任务结束并归档后再保存。暂停批次中尚未提交的镜头会保留。修改已有绑定前，先完成待处理任务。配音页自动使用绑定中的本地转发端口。

在这一绑定下，用 `NARRATION_GPU_UUID=<GPU UUID> bash launch.sh --managed-gpu` 启动共享配音服务。需要改变远端端口时，将 `NARRATION_PORT` 设为绑定中的配音云端端口。两个服务都要在线，使用「检测两项服务」检查 GPU UUID、引擎、对齐能力及实例实际占用的显存。此前可用独立 CPU 模式验收配音。

在已完成 RTX 5090 基线的实例上，TorchCodec 和 FFmpeg 动态库放在独立目录。启动托管服务时使用这组路径。

```bash
cd /root/tubeaifolw-narration
export NARRATION_GPU_UUID="$(nvidia-smi --query-gpu=uuid --format=csv,noheader)"
export NARRATION_ENV_ROOT="$PWD/env/blackwell"
export PYTHONPATH="$NARRATION_ENV_ROOT/audio-packages"
export LD_LIBRARY_PATH="$NARRATION_ENV_ROOT/ffmpeg-lib:/root/miniconda3/lib/python3.10/site-packages/av.libs"
bash launch.sh --managed-gpu
```

图视频批次可连续运行当前图片或视频阶段。切换前 TubeAiFolw 等待两个远端队列清空，请求卸载模型，并检查全卡已用显存回到 2048 MiB 以内。下载和归档不占推理时段。请通过 TubeAiFolw 提交该卡的生成任务，直接在 ComfyUI 提交的任务不受本地队列约束。

定时和手动关机都会检查云端任务及归档。定时关机遇到忙碌会在执行窗口内继续等待，超出期限后记录为错过。通过 TubeAiFolw 开机后会自动恢复调度。若在平台侧重新开机，或关机结果未能确认，可在平台确认实例运行后选择「核对并恢复调度」。

## 正式配音与长稿恢复

更新 `TubeAiFolwNarration` 节点和 `align.py` 后，在「配音生成」新建或选择计划，于「执行位置」选择已绑定的云 GPU 实例。本地是默认执行位置。云端支持普通话 IndexTTS 和粤语 CosyVoice2，提交时会固定目标实例、参考音频和音色参数。

同一批最多四段及 2,400 个非空白字符。云端每批加载一次配音模型及一次对齐模型，本地逐段校验与归档 WAV。暂停后，已提交的批次仍会查询和归档。恢复时复用已归档的分段，提交结果不确定时先核对原批次。完整 WAV 生成后，口播 SRT 按分段实测时长累计到全稿时间轴。字幕失败可单独重试缺失的对齐分段。

使用已关联配音的分镜创建全部镜头批次时，可勾选「使用关联配音」。批次归档一份已完成的 WAV，并校验分镜连续性和旁白时长。重新合并继续使用同一份快照。

## 验收

1. 在「系统设置 → 云 GPU 平台」确认保存了目标实例的应用内 SSH 连接。
2. 打开「云 GPU 配音测试」，选择该 SSH 连接并点击「检测配音连接」。本地转发默认使用 18191，远端固定使用 8191。页面显示独立实例报告的设备和检测到部署文件的引擎。
3. 保持「要求实际使用 GPU」开启，分别用普通话 IndexTTS 和粤语 CosyVoice2 音色提交短稿。检查任务记录中的实际推理设备、稿件、WAV 试听和下载。粤语音色需要参考原稿。
4. 「同时生成 SRT」默认开启。同一次任务生成 WAV 后使用云端强制对齐，本地按原稿标点断句并归档 SRT。测试记录提供两个下载入口和对齐时间戳。对齐失败时仍可试听和下载 WAV。
5. 检查应用重启后能继续查询已提交任务，再检查图视频服务仍能从原端口和原队列处理已有任务。

测试记录、参考音频快照和归档后的 WAV、SRT 保存于本地工作目录的 `cloud-tts-tests`。正式任务的逐字稿、分段 WAV、完整 WAV 和 SRT 保存于 `voice_generations` 下的任务目录。云端参考音频写入独立实例的输入目录，WAV 写入输出目录。云端文件由实例管理者按需清理。粤语内容可通过试听复核，强制对齐提供时间戳。
