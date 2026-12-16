# 云端配音的独立 ComfyUI 环境

云端配音验收使用独立目录 `/root/tubeaifolw-narration`，通过 SSH 转发访问远端 `127.0.0.1:8191`。现有图视频服务继续使用自己的 Python 环境和端口。配音的输入、输出、临时文件、用户目录和下载缓存由独立进程管理。已上传的模型从 `/root/ComfyUI/models/TTS` 读取。

## 部署文件

- `comfy/` 保存独立的 ComfyUI 源码快照。
- 将 `scripts/cloud_narration/nodes.py` 部署为 `state/custom_nodes/TubeAiFolwNarration/__init__.py`。
- 将 `scripts/cloud_narration/align.py` 复制到 `runners/`。从 `backend/app/integrations/tts/` 同时复制 `qwen3_tts_runner.py`、`index_tts_runner.py`、`cosyvoice_runner.py`、`runner_io.py` 和 `cantonese_qc.py` 到该目录。
- 将 `scripts/cloud_narration/launch.sh` 复制到独立实例根目录。
- `env/comfy`、`env/index`、`env/cosyvoice` 和 `env/align` 分别提供自己的 `bin/python`。ComfyUI 环境需要 SoundFile，对齐环境使用 `qwen-asr==0.0.6` 和 SoundFile。IndexTTS 及 CosyVoice 源码和依赖分别与当前权重匹配，源码目录为 `engines/index` 和 `engines/cosyvoice`。
- 装有多套运行环境时，可在启动前将 `NARRATION_ENV_ROOT` 指向包含 `comfy`、`index`、`cosyvoice` 和 `align` 的绝对路径。ComfyUI、健康检查和推理节点会使用同一套目录，便于在验收环境和原环境间切换。

用 `bash launch.sh` 启动时，CUDA 对该进程及其子进程不可见。CPU 推理同样会占用宿主机资源，安排在验收窗口执行。多 GPU 主机可将已分配给配音的显卡 UUID 传入 `NARRATION_GPU_UUID`，再用 `bash launch.sh --dedicated-gpu` 启动。该入口拒绝在单卡主机启动 GPU 模式。

## 可选的双模型常驻

默认沿用顺序子进程。常驻模式需要新版节点、`runners/align.py`、`runners/qwen3_tts_runner.py`、`runner_io.py` 和新增的 `scripts/cloud_narration/resident.py`（放在 `runners/`）。独立环境 `env/align` 必须能在同一个 Python 进程内导入两套模型依赖，且只能看到一张 CUDA 卡。实际显存峰值和依赖兼容性仍待实机验证。

仅在受控验收时为配音服务设置 `NARRATION_RESIDENT=1`。英文 Qwen3-TTS 或英文对齐首次执行时按需加载两套权重。每次请求重新读取参考音频、原稿和语速，重新生成音色提示。其他引擎仍按请求启动独立子进程。加载失败先等待进程退出，再按顺序执行。推理已经开始时保留分段检查点，禁止整批自动重发。缺少 CUDA 时停止常驻推理。

| 节点接口 | 行为 |
|---|---|
| `GET /tubeaifolw/narration/resident` | 返回协议版本 1、启用状态、忙闲、进程状态、模型、设备和错误码。readiness 中的 resident 字段提供相同信息。 |
| `POST /tubeaifolw/narration/resident/load` | 幂等加载。仅在调度已给 G1 放行且队列空闲时使用。正常生产由节点首次推理触发加载。 |
| `POST /tubeaifolw/narration/resident/release` | 忙时不打断推理。空闲时关闭通信通道并等待进程退出。后端复查状态后才继续 ComfyUI 清理，托管连接还要复核物理显存。 |

`oom` 表示显存不足，`incompatible_runner` 表示常驻脚本缺失或版本不匹配。旧节点没有状态路由时走兼容路径。回退时先停止新提交，等在途推理核对完毕并确认释放，再移除环境变量并重启配音服务。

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

同步更新 `launch.sh`、`TubeAiFolwNarration` 节点、`runner_io.py`、`qwen3_tts_runner.py`、`align.py` 并重启配音服务后，在「配音生成」新建或选择计划，于「执行位置」选择已绑定的云 GPU 实例。本地是默认执行位置。云端支持英文 Qwen3-TTS、普通话 IndexTTS 和粤语 CosyVoice2，提交时会固定目标实例、参考音频和音色参数。

节点检查三个推理脚本的 BATCH_RUNNER_PROTOCOL 标记，版本不一致时关闭长批次并将受影响的能力标为不可用。上传期间客户端会续期，提交前再次核对批次归属。

新版节点允许英文 Qwen3-TTS 和单独字幕对齐每次提交最多 20 段。其他配音引擎和旧版节点仍限制为 4 段、2,400 个非空白字符。暂停后需等待已提交批次结束，长批次可能延长等待时间。

Qwen3-TTS 每段默认最多生成 4096 个音频 token。已有云端实例需同步更新 `runners/qwen3_tts_runner.py` 才能使用新默认值。云端 Qwen3-TTS 每次请求的推理超时按提交段数 × 600 秒计算，以便显存不足时逐段回退。更新节点并重启配音服务后，配音页可显示本批已生成段数、当前推理组大小和整卡利用率（单卡可用时）。总进度按已归档分段统计，包含之前批次的成果。旧节点不提供实时数据时仍可正常配音。

节点报告 `mixed_qwen: true` 时，英文 Qwen3-TTS 默认一次提交最多 20 段，同一请求只加载一次模型，每个任务的参考音色只提取一次。当前任务的末组不足 4 段时，可从同一连接、同一引擎和语言的下一条等待任务补齐。两个任务分别应用自己的音色、参考原稿和语速。例：A 有 9 段，B 有 11 段，第一次请求包含 A 的 9 段和 B 的前 3 段，第二次包含 B 的剩余 8 段。两个任务分别统计进度和归档，暂停只阻止后续提交。共享请求未返回前需等待整个请求推理和对齐结束。响应丢失时两个任务按同一个请求编号核对，不重新提交。仅支持 `long_batch` 的旧节点可在参考音频哈希、参考原稿和语速都一致时共用一份音色补位，否则独立提交。配音页分别显示当前任务完成量和联合批次总段数、正在推理的段数。后端 INFO 日志记录补位或跳过原因。

混合音色请求按队列顺序分组，单任务默认按文本长度或音频时长降序分组。Qwen3-TTS 每组最多 4 段，对齐从 4 段起步，最多 16 段。显存紧张时单段运行，推理异常时减半重试，直至单段。单段音频仍须在 5 分钟以内。配音结束并释放模型后再加载对齐模型。

可在配音服务启动环境中设置 `NARRATION_TTS_BATCH` 和 `NARRATION_ALIGN_BATCH` 为 `auto`（默认）或正整数，重启后生效。配置值忽略首尾空格和大小写，非法值会记录警告并回退为逐段运行。固定值仍允许缩批。云端 Qwen3-TTS 在加载模型和参考音色后，若 GPU 总显存至少 30 GiB 且空闲至少 10 GiB，每组文本预算提高到 12,000 个字符，否则保持 4,400 个字符。对齐每组最多 600 秒音频，单条超出组预算时单独处理，仍受单段校验限制。普通推理异常只拆分当前组，显存不足会降低本次运行后续组的上限。用相同文稿和音色分别在两项均为 1 和自动模式下新建任务，对比整篇耗时、音质和时间戳。配音服务日志中 `narration stage=` 标记模型准备时间和各组推理耗时，`peak_allocated_mib` 为该进程 PyTorch 峰值分配量，不含其他进程。

云端每批加载一次配音模型及一次对齐模型，本地逐段校验与归档 WAV。暂停后，已提交的批次仍会查询和归档。恢复时复用已归档的分段，提交结果不确定时先核对原批次。完整 WAV 生成后，口播 SRT 按分段实测时长累计到全稿时间轴。字幕失败可单独重试缺失的对齐分段。

使用已关联配音的分镜创建全部镜头批次时，可勾选「使用关联配音」。批次归档一份已完成的 WAV，并校验分镜连续性和旁白时长。重新合并继续使用同一份快照。

## 验收

1. 在「系统设置 → 云 GPU 平台」确认保存了目标实例的应用内 SSH 连接。
2. 在「系统设置 → 云 GPU 平台 → GPU 实例与调度」保存实例绑定并点击「检测两项服务」，核对 GPU UUID、配音引擎和对齐能力。
3. 在「配音生成 → 执行位置」选择该云 GPU 实例，分别用普通话 IndexTTS 和粤语 CosyVoice2 音色提交短稿。正式任务会校验模型使用 CUDA。粤语音色需要参考原稿。
4. 在配音任务卡片试听并下载 WAV，下载口播 SRT 核对文本和时间戳。对齐失败时仍可试听和下载 WAV。
5. 检查应用重启后能继续查询已提交任务，再检查图视频服务仍能从原端口和原队列处理已有任务。

测试记录、参考音频快照和归档后的 WAV、SRT 保存于本地工作目录的 `cloud-tts-tests`。正式任务的逐字稿、分段 WAV、完整 WAV 和 SRT 保存于 `voice_generations` 下的任务目录。云端参考音频写入独立实例的输入目录，WAV 写入输出目录。云端文件由实例管理者按需清理。粤语内容可通过试听复核，强制对齐提供时间戳。

### 调整云端配音提交规模

新版启动脚本使用 `--dedicated-gpu` 时，节点通过 `dedicated_gpu: true` 声明独占模式，默认每次最多提交 20 段。共享 GPU 或未声明模式时，支持混合音色的 Qwen3-TTS 默认 20 段，其余默认 4 段。共享 GPU 的混合音色节点在没有合适补位任务时，先提交完整的四段组，余下不足四段的部分在下一批重新检查队列。例如 A 有 13 段，先提交 12 段，如果 B 在推理期间入队，下一批可提交 A 的第 13 段和 B 的前 3 段。仅剩不足四段时立即调度，不等待新任务。在本地后端启动环境设置 `NARRATION_SUBMIT_BATCH` 后重启后端可覆盖默认值，整数限制在 1～20，解析失败时使用对应模式的默认值。提交前协商实际清单，已提交批次保持不变。旧节点和其他配音引擎仍受原有上限约束。

字幕对齐逐段原子保存时间戳。对齐子进程超时或异常退出时，节点会读取已保存结果。单段 WAV 损坏或超长时，客户端继续归档其余有效分段，重试时复用已归档结果。

云端显存统计不可用时，当前推理进程会保留已完成结果并切换为逐段运行。下载期间客户端逐段续期，发布 WAV 前再次检查批次归属。新版节点可为缺失音频或单独重试的字幕报告超时、进程异常或分段推理失败。能识别的单段显存不足会单独提示。
