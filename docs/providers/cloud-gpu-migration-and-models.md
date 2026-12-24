# TubeAiFolw 云 GPU 调度业务分析、代码同步清单与模型下载手册

本文档面向 **将 TubeAiFolw 快速切换到新云 GPU 平台** 的场景，整理了：

1. 当前项目中云 GPU 调度涉及的全部业务逻辑与平台耦合点；
2. 哪些云端业务代码已在本地仓库、哪些需要从当前云 GPU 同步回本地；
3. 全量视觉（图片/视频）与云配音（TTS/强制对齐）模型的存放路径、官方下载地址、依赖模型及一键下载命令。

---

## 1. 云 GPU 调度业务逻辑与平台切换分析

当前项目的云 GPU 业务分为 **四层**，其中只有第一层（平台控制面）强绑定了「优云智算（CompShare）」，其余三层均基于通用 SSH + ComfyUI HTTP 接口构建。

### 1.1 架构分层与代码入口

| 层级 | 核心职责 | 关键代码位置 | 是否绑定云平台 |
| --- | --- | --- | --- |
| **1. 平台控制面** | 查询实例列表、状态、卡数、抢占式标记；手动/定时开关机 | [compute.py](../../backend/app/providers/compute.py)、[compshare.py](../../backend/app/integrations/compshare.py)、[bootstrap.py](../../backend/app/providers/bootstrap.py)、[compute_service.py](../../backend/app/services/compute_service.py)、[compute_power_scheduler.py](../../backend/app/services/compute_power_scheduler.py)、[api/compute.py](../../backend/app/api/compute.py) | **是（当前仅接入优云智算）** |
| **2. SSH 隧道与远端探针** | 维护 8188（视觉）/ 8191（配音）本地转发、主机指纹固定、读取容器 cgroup 内存、按需启停云配音进程 | [ssh_tunnel.py](../../backend/app/integrations/ssh_tunnel.py)、[ssh_password.py](../../backend/app/integrations/ssh_password.py)、[ssh_trust.py](../../backend/app/integrations/ssh_trust.py)、[narration_start.py](../../backend/app/integrations/narration_start.py) | 否（仅依赖标准 Linux + SSH + 固定目录约定） |
| **3. 单卡三组调度与显存交接** | G1 配音 > G2 图片 > G3 视频严格优先级；180s 租约与事务复核；跨组双队列排空、常驻释放、`POST /free` 与物理 GPU UUID / 显存（≤ 2048 MiB）核验；300s 空闲卸载与容器内存保护（90% 停交 / 80% 恢复） | [cloud_gpu_policy.py](../../backend/app/services/cloud_gpu_policy.py)、[cloud_gpu.py](../../backend/app/services/cloud_gpu.py)、[comfy_memory.py](../../backend/app/services/comfy_memory.py)、[cloud_gpu_monitor.py](../../backend/app/services/cloud_gpu_monitor.py)、[api/cloud_gpu.py](../../backend/app/api/cloud_gpu.py) | 仅在绑定/关机/恢复时校验一次平台实例状态 |
| **4. 业务执行队列** | G1 正式云配音与补字幕、云配音测试；G2 分镜/参考图（含 FLUX 3 合批）；G3 图生视频（LTX 2.5） | [cloud_voice.py](../../backend/app/services/narration/cloud_voice.py)、[cloud_tts.py](../../backend/app/services/narration/cloud_tts.py)、[shot_image_queue.py](../../backend/app/services/shot_image_queue.py)、[shot_workflows.py](../../backend/app/services/shot_workflows.py)、[flux_pair.py](../../backend/app/integrations/flux_pair.py) | 否（完全基于 ComfyUI API） |

### 1.2 切换云 GPU 平台时的精确耦合点

未来切换其他云 GPU 平台（如 AutoDL、RunPod、Vast.ai、Lambda、自建机房等）时，只需要关注以下 **3 类耦合点**：

#### （1）平台控制面耦合（优云智算硬编码位置）

`ComputeProvider` 协议（[compute.py](../../backend/app/providers/compute.py)）本身已经抽象了 `list_instances`、`start_instance`、`stop_instance` 三个方法，但目前有 4 处写死了优云智算：

1. **创建连接接口**（[api/compute.py](../../backend/app/api/compute.py)）：`ConnectionCreate` 固定要求 `public_key` / `private_key`，`credential_id` 前缀固定为 `"compshare-"`，未接收 `provider` 字段。
2. **默认 Provider 注册**（[bootstrap.py](../../backend/app/providers/bootstrap.py)、[registry.py](../../backend/app/providers/registry.py)、[models/compute.py](../../backend/app/models/compute.py)）：仅注册了 `"compute.compshare"`。
3. **实例状态字符串与校验**（[compute_service.py](../../backend/app/services/compute_service.py)、[cloud_gpu.py](../../backend/app/services/cloud_gpu.py)、[api/cloud_gpu.py](../../backend/app/api/cloud_gpu.py)）：
   - `PUT /api/cloud-gpu-instances/{visual_port}` 绑定单卡调度时，会调用 `compute_service.get_instance()` 校验 `gpu_count <= 1`；
   - 关机保护 `reserve_shutdown` / `_release_previous` 和恢复调度 `POST /resume` 会校验 `instance.state == "Running"` 或 `"Stopped"`。
4. **前端现状**：当前 [CloudGpuSettings.vue](../../frontend/src/pages/settings/CloudGpuSettings.vue) 只挂载了 `GpuSchedule`（单卡调度队列与配音检测）和 `CloudGenerationSettings`（ComfyUI SSH 连接与工作流），前端并未直接调用 `/api/compute/connections`。

> **快速切换建议**：
> - **方案 A（最快，零平台 API 适配）**：新增一个通用 `compute.ssh_manual` Provider（只返回人工登记的单卡 `Running` 实例，不调云商 API，支持直连任意带 SSH 的云卡或物理机）。这样新平台 5 分钟即可接入完整 G1/G2/G3 单卡调度。
> - **方案 B（需要自动/定时开关机）**：为目标平台实现 `ComputeProvider`（3 个方法，状态统一映射到 `"Running"` / `"Stopped"`），在 `bootstrap_providers()` 注册，并将 `api/compute.py` 的 `ConnectionCreate` 扩展为支持 `provider` 与通用凭据字段。

#### （2）云端宿主机路径硬编码

以下文件在远端 Linux 上使用了固定路径，若新平台默认数据盘不是 `/root`（例如 `/workspace` 或 `/root/autodl-tmp`），**最快的兼容方式是在新机创建软链接指向标准路径**（如 `ln -s /workspace/ComfyUI /root/ComfyUI`、`ln -s /workspace/tubeaifolw-narration /root/tubeaifolw-narration`），或同步调整下列位置：

- [narration_start.py](../../backend/app/integrations/narration_start.py)：硬编码 `/root/miniconda3/bin`、`/root/tubeaifolw-narration`、`$PWD/env/blackwell`、`/root/miniconda3/lib/python3.10/site-packages/av.libs`，依赖 `bash`、`flock`、`nvidia-smi`、`nohup`。
- [scripts/cloud_narration/nodes.py](../../scripts/cloud_narration/nodes.py)：第 25 行硬编码 `MODELS = Path("/root/ComfyUI/models/TTS")`。
- [scripts/comfyui_task_cleanup.py](../../scripts/comfyui_task_cleanup.py)：硬编码 `/root/ComfyUI` 与 `/root/tubeaifolw-narration/state`。

#### （3）容器内存监控依赖（自动降级）

- [ssh_tunnel.py](../../backend/app/integrations/ssh_tunnel.py) 的 `container_memory()` 通过密码 SSH 隧道读取 `/sys/fs/cgroup/memory.current`、`memory.max`、`memory.stat`（cgroup v2）。
- 若新平台使用密钥 SSH、无 cgroup v2 或为裸金属主机，该函数会返回 `None` 并自动降级，不影响队列检查与显存核验。

---

## 2. 云端业务代码清单与同步回本地指南

### 2.1 已在本地仓库的云端业务代码（本地即权威源）

以下云端运行的业务代码**已经在当前 Git 仓库中**，切换新平台时直接从本地推送即可，无需依赖旧机：

| 本地仓库路径 | 云端目标路径 | 用途 |
| --- | --- | --- |
| `scripts/cloud_narration/launch.sh` | `/root/tubeaifolw-narration/launch.sh` | 独立配音 ComfyUI 启动脚本（单卡 `--managed-gpu` / 独占 `--dedicated-gpu`） |
| `scripts/cloud_narration/nodes.py` | `/root/tubeaifolw-narration/state/custom_nodes/TubeAiFolwNarration/__init__.py` | 配音与强制对齐自定义节点、进度/GPU/常驻状态 HTTP 接口 |
| `scripts/cloud_narration/align.py` | `/root/tubeaifolw-narration/runners/align.py` | Qwen3-ForcedAligner 批量对齐执行器 |
| `scripts/cloud_narration/resident.py` | `/root/tubeaifolw-narration/runners/resident.py` | 可选 G1 双模型常驻工作进程（`NARRATION_RESIDENT=1`） |
| `backend/app/integrations/tts/qwen3_tts_runner.py` | `/root/tubeaifolw-narration/runners/qwen3_tts_runner.py` | 英文 Qwen3-TTS 推理脚本 |
| `backend/app/integrations/tts/index_tts_runner.py` | `/root/tubeaifolw-narration/runners/index_tts_runner.py` | 普通话 IndexTTS 推理脚本（旧/可选） |
| `backend/app/integrations/tts/cosyvoice_runner.py` | `/root/tubeaifolw-narration/runners/cosyvoice_runner.py` | 粤语 CosyVoice2 推理脚本（旧/可选） |
| `backend/app/integrations/tts/runner_io.py` | `/root/tubeaifolw-narration/runners/runner_io.py` | TTS Runner 通用 I/O 与进度写入 |
| `backend/app/integrations/tts/cantonese_qc.py` | `/root/tubeaifolw-narration/runners/cantonese_qc.py` | 粤语配音质检脚本（旧/可选） |
| `scripts/cloud_flux/TubeAiFolwFluxBatch/__init__.py` | `/root/ComfyUI/custom_nodes/TubeAiFolwFluxBatch/__init__.py` | FLUX 3 Klein 2~8 图合批采样自定义节点（`TubeAiFolwFluxPairV1` 等，[shot_image_queue.py](../../backend/app/services/shot_image_queue.py) 会自动探测启用） |
| `scripts/comfyui_task_cleanup.py` | `/root/.local/share/tubeaifolw/comfyui_task_cleanup.py`（当前云端以 `--hourly` 常驻运行） | 定时清理云端 24 小时前的 TubeAiFolw 临时输入/输出文件 |
| `runtimes/qwen3-tts/engine/qwen_tts/` | `/root/tubeaifolw-narration/engines/qwen/qwen_tts/` | Qwen3-TTS 推理引擎源码（需一并复制 `LICENSE`） |
| `scripts/cloud_comfyui/extra_model_paths.yaml` | `/root/ComfyUI/extra_model_paths.yaml`（可选参考） | 旧机曾用于映射 `models/ckpt`；舍弃 LTX 2.3 后，FLUX 3 与 LTX 2.5 均使用标准 ComfyUI 模型目录，新机默认无需额外配置 |
| `scripts/cloud_comfyui/requirements-*-freeze.txt` | 参考锁定清单（视觉 / 配音 ComfyUI / 对齐环境） | 已从当前云 GPU 导出的 Python 依赖锁定清单（含 `flash_attn 2.8.3+cu130torch2.10` 与 Blackwell `sageattn3`） |
| `examples/flux3_klein_production_api.json` | `/root/ComfyUI/user/default/workflows/` | FLUX 3 Klein 生产出图 API 工作流（已核对与云端及本地数据库绑定完全一致：正向 `4`、负向 `5`、输出 `9`、`cfg=1.0`、`steps=8`） |
| `examples/image_flux3_klein_base_1280x720_api.json` | `/root/ComfyUI/user/default/workflows/` | FLUX 3 Klein Base + Prompt Upsampler API 工作流（可选） |
| `examples/video_ltx2_5_i2v_api1_no_audio.json` | `/root/ComfyUI/user/default/workflows/` | LTX 2.5 图生视频 API 工作流（已核对与云端及本地数据库绑定完全一致：源图 `395`、提示词 `398:376`、输出 `75`、时长 `398:362`） |

### 2.2 当前云 GPU 实机核对结果（2026-12-24 已直连同步）

已通过保存的 SSH 连接对当前线上 RTX 5090 实例完成只读拉取与逐文件比对，关键结论如下：

1. **已完全同步并确认一致的文件**：
   - `TubeAiFolwFluxBatch/__init__.py`、`nodes.py`、`qwen3_tts_runner.py`、`cosyvoice_runner.py`、`runner_io.py`、`cantonese_qc.py`、`flux3_klein_production_api.json`、`video_ltx2_5_i2v_api1_no_audio.json` 均与本地仓库**逐字节一致**。
   - **LTX 2.3 已明确舍弃**：旧机上的 LTX 2.3 工作流与权重不再迁往新服务器。
2. **已从云端补充同步到本地仓库的文件**：
   - [extra_model_paths.yaml](../../scripts/cloud_comfyui/extra_model_paths.yaml)（参考存档）
   - 三个 Python 环境的依赖锁定清单：[requirements-visual-freeze.txt](../../scripts/cloud_comfyui/requirements-visual-freeze.txt)、[requirements-narration-comfy-freeze.txt](../../scripts/cloud_comfyui/requirements-narration-comfy-freeze.txt)、[requirements-narration-align-freeze.txt](../../scripts/cloud_comfyui/requirements-narration-align-freeze.txt)
3. **三处代码差异核查（本地仓库更新，禁止用旧云端反向覆盖）**：
   - `align.py`：本地已包含步骤 4 的 `RESIDENT_RUNNER_PROTOCOL = 2` 双模型常驻协议，云端为旧版。
   - `index_tts_runner.py`：本地已修复 TorchCodec `int16` 写入问题（改用 `soundfile.write`），云端为旧版。
   - `launch.sh`：本地已支持 `--dedicated-gpu` 的 `NARRATION_DEDICATED_GPU=1` 标记；云端多了 `export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"`（本地 `nodes.py` 已默认设置该环境变量）。
4. **ComfyUI 服务端版本、插件与本地补丁说明**：
   - ComfyUI 基线提交确认：`b5a432157de6b8884f81104cd02926adf4d597e4`。
   - `/root/ComfyUI/server.py` 仅有一处旧机本地补丁（注入 `comfy_auth.create_auth_middleware` 做 Bearer 鉴权），**迁到新机时不应携带**，新机按手册只监听 `127.0.0.1:8188` 走应用内 SSH 隧道即可。
   - 已安装的第三方 `custom_nodes`（均非核心工作流强依赖，按需安装）：`ComfyUI-Manager`（`7e1af9c2`）、`ComfyUI-Crystools`（`2f18256`）、`ComfyUI-DD-Translation`（`9cc769b`）、`ComfyUI-GGUF`；**核心业务仅依赖自研的 `TubeAiFolwFluxBatch`**。

### 2.3 一键从当前云 GPU 同步到本地的参考命令（PowerShell）

在项目根目录执行，将 `$Source` 替换为当前云 GPU 的 SSH 别名（只拉取代码、工作流与配置清单，不拉取大权重与敏感凭据）：

```powershell
$Source = Read-Host '输入当前云 GPU 的 SSH 别名'
$Out = ".\tmp\cloud-sync-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
New-Item -ItemType Directory -Force -Path "$Out\workflows", "$Out\narration-code", "$Out\env-locks" | Out-Null

# 1. 同步线上工作流与 extra_model_paths.yaml
scp "${Source}:/root/ComfyUI/user/default/workflows/*.json" "$Out\workflows\"
scp "${Source}:/root/ComfyUI/extra_model_paths.yaml" "$Out\" 2>$null

# 2. 同步线上配音脚本与节点，便于与本地仓库 diff
scp "${Source}:/root/tubeaifolw-narration/launch.sh" "$Out\narration-code\"
scp "${Source}:/root/tubeaifolw-narration/state/custom_nodes/TubeAiFolwNarration/__init__.py" "$Out\narration-code\nodes.py"
scp "${Source}:/root/tubeaifolw-narration/runners/*.py" "$Out\narration-code\"
scp "${Source}:/root/ComfyUI/custom_nodes/TubeAiFolwFluxBatch/__init__.py" "$Out\narration-code\flux_batch_init.py" 2>$null

# 3. 导出 ComfyUI 版本、插件清单、模型清单与 Python 依赖锁定
ssh $Source @'
echo "=== ComfyUI HEAD ==="
git -C /root/ComfyUI rev-parse HEAD 2>/dev/null || true
echo "=== Custom Nodes ==="
for d in /root/ComfyUI/custom_nodes/*/; do
  echo "$d $(git -C "$d" remote get-url origin 2>/dev/null || true) $(git -C "$d" rev-parse --short HEAD 2>/dev/null || true)"
done
echo "=== Models ==="
find /root/ComfyUI/models -maxdepth 3 \( -type f -o -type l \) | sort
echo "=== Crontab ==="
crontab -l 2>/dev/null || true
'@ > "$Out\server-inventory.txt"

ssh $Source '/root/miniconda3/bin/python -m pip freeze' > "$Out\env-locks\visual-pip-freeze.txt"
ssh $Source '/root/tubeaifolw-narration/env/blackwell/comfy/bin/python -m pip freeze' > "$Out\env-locks\narration-comfy-pip-freeze.txt"
ssh $Source '/root/tubeaifolw-narration/env/blackwell/align/bin/python -m pip freeze' > "$Out\env-locks\narration-align-pip-freeze.txt"

Write-Host "同步完成：$Out"
```

---

## 3. 全量模型、下载地址与依赖模型清单

> **磁盘与授权提示（已按实机文件大小核对）**：
> - **新机完整主力组合**（FLUX 3 Klein 约 **10.3 GiB** + LTX 2.5 约 **37.0 GiB** + 英文 Qwen3-TTS/Aligner 约 **6.0 GiB**）合计仅约 **53.3 GiB**（已舍弃旧 LTX 2.3）。加上 Python 运行环境与临时产物，建议新云 GPU 实例预留至少 **100~120 GiB** 可用磁盘空间即可。
> - 标有 **Gated（需授权）** 的 HuggingFace 仓库，需先登录 HuggingFace 账号在对应仓库页面同意协议，再通过 `HF_TOKEN` 下载。国内网络受限时可配置 `HF_ENDPOINT=https://hf-mirror.com` 或使用 ModelScope 镜像。

### 3.1 G2 图片生成模型（FLUX 3 Klein）

#### A. 生产主力方案（Distilled INT8，对应 `examples/flux3_klein_production_api.json`）

| 角色 | 文件名 | 云端目标路径（相对 `/root/ComfyUI/models/`） | 实机大小 | 官方仓库与下载地址 | 授权 |
| --- | --- | --- | --- | --- | --- |
| **主扩散模型** | `flux3-image-klein-int8-convrot.safetensors` | `diffusion_models/flux3-image-klein-int8-convrot.safetensors` | 5.43 GiB (5,558 MiB) | [black-forest-labs/flux-3-image-klein-comfy](https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy) | Gated（FLUX Kommunity） |
| **文本编码器（必选依赖）** | `qwen3vl_4b_int8_convrot.safetensors` | `text_encoders/qwen3vl_4b_int8_convrot.safetensors` | 4.52 GiB (4,634 MiB) | [black-forest-labs/flux-3-image-klein-comfy](https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy) | Gated（FLUX Kommunity） |
| **VAE（必选依赖）** | `flux2-vae.safetensors` | `vae/flux2-vae.safetensors` | 321 MiB | [Comfy-Org/flux2-dev](https://huggingface.co/Comfy-Org/flux2-dev/blob/main/split_files/vae/flux2-vae.safetensors) | 公开 |

#### B. Base 高质版方案（可选，对应 `examples/image_flux3_klein_base_1280x720_api.json`）

在复用上述 `qwen3vl_4b_int8_convrot.safetensors` 与 `flux2-vae.safetensors` 的基础上，额外依赖：

| 角色 | 文件名 | 云端目标路径（相对 `/root/ComfyUI/models/`） | 预估大小 | 官方仓库与下载地址 |
| --- | --- | --- | --- | --- |
| **Base 扩散模型** | `flux3-image-klein-base-int8-convrot.safetensors` | `diffusion_models/flux3-image-klein-base-int8-convrot.safetensors` | ~5.8 GB | [black-forest-labs/flux-3-image-klein-comfy](https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy) |
| **提示词扩写模型（可选依赖）** | `qwen3.5_9b_flux3_prompt_upsampler_w4a8.safetensors` | `text_encoders/qwen3.5_9b_flux3_prompt_upsampler_w4a8.safetensors` | ~6.7 GB | [black-forest-labs/flux-3-image-klein-comfy](https://huggingface.co/black-forest-labs/flux-3-image-klein-comfy) |

---

### 3.2 G3 视频生成模型（LTX 2.5 I2V）

> 对应 `examples/video_ltx2_5_i2v_api1_no_audio.json`（旧版 LTX 2.3 已舍弃，新机无需部署）。
> 注意：即使工作流输出无音频视频，节点 `LTXVEmptyLatentAudio` + `LTXVConcatAVLatent` 依然**强依赖** `ltx-2.5-audio-vae-bf16.safetensors`，不可省略。

| 角色 | 文件名 | 云端目标路径（相对 `/root/ComfyUI/models/`） | 实机大小 | 官方仓库与下载地址 | 授权 |
| --- | --- | --- | --- | --- | --- |
| **主视频模型（Distilled INT8）** | `ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors` | `diffusion_models/ltx2.5/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors` | 20.03 GiB (20,508 MiB) | [Lightricks/LTX-2.5](https://huggingface.co/Lightricks/LTX-2.5) | Gated（LTX-2.x License） |
| **文本编码器（必选依赖）** | `gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors` | `text_encoders/gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors` | 14.32 GiB (14,661 MiB) | [Lightricks/LTX-2.5](https://huggingface.co/Lightricks/LTX-2.5) | Gated |
| **视频 VAE（必选依赖）** | `ltx-2.5-video-vae-bf16.safetensors` | `vae/ltx-2.5-video-vae-bf16.safetensors` | 1.37 GiB (1,404 MiB) | [Lightricks/LTX-2.5](https://huggingface.co/Lightricks/LTX-2.5) | Gated |
| **音频 VAE（必选依赖）** | `ltx-2.5-audio-vae-bf16.safetensors` | `vae/ltx-2.5-audio-vae-bf16.safetensors` | 348 MiB | [Lightricks/LTX-2.5](https://huggingface.co/Lightricks/LTX-2.5) | Gated |
| **2x 潜空间放大器（必选依赖）** | `ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors` | `latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors` | 950 MiB | [Lightricks/LTX-2.5](https://huggingface.co/Lightricks/LTX-2.5) | Gated |

---

### 3.3 G1 云端配音与强制对齐模型（统一位于 `/root/ComfyUI/models/TTS/`）

#### A. 当前主力：英文配音 + 强制对齐（必装）

> 本地项目 `D:\TubeAIFlow\models\` 已存有完整副本，可直接 `scp` 上传，或从 HuggingFace 重新下载。

| 模型目录 | 关键校验文件与依赖子目录 | 引擎源码依赖 | 官方下载地址 |
| --- | --- | --- | --- |
| `Qwen3-TTS-12Hz-1.7B-Base/` | `config.json`、`model.safetensors`、完整 **`speech_tokenizer/`**（含 `speech_tokenizer/model.safetensors`、`config.json`）及全部 tokenizer 文件 | 本地 `runtimes/qwen3-tts/engine/qwen_tts/` → 云端 `engines/qwen/qwen_tts/` | [Qwen/Qwen3-TTS-12Hz-1.7B-Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base) |
| `Qwen3-ForcedAligner-0.6B/` | `config.json`、`model.safetensors` 及全部 tokenizer / 词表 / 预处理配置 | Python 包 `qwen-asr==0.0.6`、`transformers==4.57.6` | [Qwen/Qwen3-ForcedAligner-0.6B](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B) |

#### B. 旧/可选：中文普通话与粤语配音（仅在需要云端中/粤语配音时安装）

| 模型目录 | 关键校验文件与依赖子模型 | 离线缓存依赖 | 引擎源码与下载地址 |
| --- | --- | --- | --- |
| `IndexTTS/` | `config.yaml`、`bigvgan_generator.pth`、`gpt.pth`、`bpe.model`、`dvae.pth` | `cache/wetextprocessing/`（`WeTextProcessing==1.3.0`） | 源码：[index-tts/index-tts](https://github.com/index-tts/index-tts)（本地候选 `runtimes/index-tts/engine/`）<br>权重：[IndexTeam/Index-TTS](https://huggingface.co/IndexTeam/Index-TTS)（本地已有 `models/IndexTTS/`） |
| `Cosyvoice2-Yue-ZoengJyutGaai/` | `cosyvoice2.yaml`、`llm.pt`、`flow.pt`、`hift.pt`、`campplus.onnx`、`speech_tokenizer_v2.onnx`，以及 YAML 引用的 **`CosyVoice-BlankEN/`**（含 `model.safetensors` 与 tokenizer） | `/root/tubeaifolw-narration/cache/modelscope/hub/pengzhendong/wetext/` 下 5 个 FST（`en/tn/{tagger,verbalizer}.fst`、`zh/tn/{tagger,verbalizer,verbalizer_remove_erhua}.fst`，本地已有 `models/CosyVoice-cache/`） | 源码：[QwenAudio/CosyVoice](https://github.com/QwenAudio/CosyVoice)（含 `third_party/Matcha-TTS`，本地候选 `runtimes/cosyvoice/engine/`）<br>权重：[ASLP-lab/Cosyvoice2-Yue-ZoengJyutGaai](https://huggingface.co/ASLP-lab/Cosyvoice2-Yue-ZoengJyutGaai)（本地已有 `models/Cosyvoice2-Yue-ZoengJyutGaai/`） |

---

### 3.4 新云 GPU 一键下载模型参考命令（Linux）

在新云 GPU 上先安装 `huggingface_hub` 并配置 `HF_TOKEN`（用于 Gated 仓库），即可一键拉取当前主力组合（FLUX 3 Klein + LTX 2.5 + 英文 Qwen3-TTS/Aligner）：

```bash
export HF_TOKEN="hf_你的令牌"
# 若在国内机房无法直连 HuggingFace，取消下一行注释：
# export HF_ENDPOINT="https://hf-mirror.com"

pip install -U "huggingface_hub[cli]"

MODELS=/root/ComfyUI/models
mkdir -p "$MODELS"/{diffusion_models/ltx2.5,text_encoders,vae,latent_upscale_models,TTS}

# 1. G2 图片：FLUX 3 Klein 生产版 + VAE
huggingface-cli download black-forest-labs/flux-3-image-klein-comfy \
  diffusion_models/flux3-image-klein-int8-convrot.safetensors \
  text_encoders/qwen3vl_4b_int8_convrot.safetensors \
  --local-dir "$MODELS"

huggingface-cli download Comfy-Org/flux2-dev \
  split_files/vae/flux2-vae.safetensors \
  --local-dir /tmp/flux2-vae && \
  mv /tmp/flux2-vae/split_files/vae/flux2-vae.safetensors "$MODELS/vae/"

# 2. G3 视频：LTX 2.5 Distilled INT8 全套依赖
huggingface-cli download Lightricks/LTX-2.5 \
  ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors \
  --local-dir "$MODELS/diffusion_models/ltx2.5"

huggingface-cli download Lightricks/LTX-2.5 \
  gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors \
  --local-dir "$MODELS/text_encoders"

huggingface-cli download Lightricks/LTX-2.5 \
  ltx-2.5-video-vae-bf16.safetensors \
  ltx-2.5-audio-vae-bf16.safetensors \
  --local-dir "$MODELS/vae"

huggingface-cli download Lightricks/LTX-2.5 \
  ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors \
  --local-dir "$MODELS/latent_upscale_models"

# 3. G1 云配音：英文 Qwen3-TTS + 强制对齐
huggingface-cli download Qwen/Qwen3-TTS-12Hz-1.7B-Base \
  --local-dir "$MODELS/TTS/Qwen3-TTS-12Hz-1.7B-Base"

huggingface-cli download Qwen/Qwen3-ForcedAligner-0.6B \
  --local-dir "$MODELS/TTS/Qwen3-ForcedAligner-0.6B"
```

> 若新机 `Lightricks/LTX-2.5` 仓库内的文件带有子目录前缀（例如 `split_files/`），请按实际路径移动到上述目标目录，并保证文件名与 API 工作流 JSON 完全一致。

---

## 4. 新 GPU 服务器完整迁移实施步骤

本节按实际执行顺序整理了 **代码改造（如换云平台）→ 新机服务端部署 → 本地 TubeAiFolw 配置 → 验收切换与回退** 的完整操作清单。

### 4.1 迁移前必读：当前版本代码的 3 个硬约束

| 约束项 | 代码位置 | 迁移影响与应对 |
| --- | --- | --- |
| **本地端口不可原地换主机** | [shot_connections.py](../../backend/app/api/shot_connections.py#L138-L139) | 已保存的 `8189` 端口不能直接改成新机 IP/端口，必须为新机分配**新的本地端口**（如视觉 `8190`、配音 `18192`），验收后再切默认连接 |
| **单卡调度绑定强校验云平台实例** | [api/cloud_gpu.py](../../backend/app/api/cloud_gpu.py#L69-L73)、[compute_service.py](../../backend/app/services/compute_service.py) | `PUT /api/cloud-gpu-instances/{port}` 会查询 `ComputeConnection`（当前仅注册 `compute.compshare`）。**同优云智算换机可直接调用**；**换其他云平台须先按 4.2 节改造后端** |
| **云端固定路径约定** | [narration_start.py](../../backend/app/integrations/narration_start.py)、[nodes.py](../../scripts/cloud_narration/nodes.py#L25)、[comfyui_task_cleanup.py](../../scripts/comfyui_task_cleanup.py) | 硬编码 `/root/ComfyUI`、`/root/tubeaifolw-narration`、`/root/miniconda3`。若新平台数据盘在 `/workspace` 或 `/root/autodl-tmp`，**建软链接指向 `/root/...` 即可零改动兼容** |

---

### 4.2 切换到非优云智算平台的代码改造方案（仅跨云商时需要）

如果新服务器仍在优云智算，跳过本节直接进入 4.3。若切换到 AutoDL / RunPod / Vast.ai / 自建机房等平台，按以下两种方案二选一：

#### 方案 A：新增通用 `compute.ssh_manual` 占位 Provider（推荐，最快落地）

不对接云商开关机 API，仅通过人工登记单卡实例，让任意带 SSH 的服务器直接接入完整 G1/G2/G3 单卡调度：

1. **新增实现**：在 `backend/app/integrations/` 新增 `ssh_manual_compute.py`，实现 [ComputeProvider](../../backend/app/providers/compute.py) 的 3 个方法：
   - `list_instances(...)`：返回 1 条 `ComputeInstance(instance_id=instance_id, state="Running", gpu_count=1, is_spot=False)`；
   - `start_instance(...)` / `stop_instance(...)`：抛出 `ComputeError("COMPUTE_OPERATION_REJECTED")`（手动在云商控制台开关机）。
2. **注册 Provider**：
   - 在 [registry.py](../../backend/app/providers/registry.py) 添加 `"compute.ssh_manual"` 元数据；
   - 在 [bootstrap.py](../../backend/app/providers/bootstrap.py) 的 `bootstrap_providers()` 中绑定 `ComputeProviderRuntime("compute.ssh_manual", ...)`。
3. **放开创建连接接口**：
   - 在 [api/compute.py](../../backend/app/api/compute.py) 的 `ConnectionCreate` 增加 `provider: str = "compute.compshare"`，当 `provider == "compute.ssh_manual"` 时允许 `public_key` / `private_key` 为空（凭据存 `{}` 占位）。
4. **前端（可选）**：在 [CloudGpuSettings.vue](../../frontend/src/pages/settings/CloudGpuSettings.vue) 补充「单卡实例绑定」表单（调用 `PUT /api/cloud-gpu-instances/{visual_port}`），免去每次到 `/docs` 手动调用。

#### 方案 B：对接目标云商 API（需要自动/定时开关机时）

1. 在 `backend/app/integrations/` 实现目标平台的 `ComputeProvider`（如 `autodl.py` / `runpod.py`），将平台状态统一映射为 `"Running"` / `"Stopped"`，`gpu_count` 如实返回物理卡数。
2. 同方案 A 第 2～3 步注册新 `provider_id` 并扩展 `ConnectionCreate` 接收对应凭据字段（通过 `credential_store.store_secret` 加密存储，不落明文）。

---

### 4.3 新 GPU 服务器端部署清单

#### 第 1 步：基础检查与目录软链接

在新机 SSH 终端执行：

```bash
nvidia-smi --query-gpu=index,name,uuid,driver_version,memory.total --format=csv
df -h
for tool in bash python3 git flock nohup sha256sum; do command -v "$tool"; done

# 若数据盘挂载在 /workspace（例如 RunPod），建立标准软链接：
# mkdir -p /workspace/ComfyUI /workspace/tubeaifolw-narration
# ln -sfn /workspace/ComfyUI /root/ComfyUI
# ln -sfn /workspace/tubeaifolw-narration /root/tubeaifolw-narration
```

记下输出的 **物理 GPU UUID**（格式 `GPU-xxxxxxxx-...`）。

#### 第 2 步：部署视觉 ComfyUI（`127.0.0.1:8188`）

1. 拉取 ComfyUI 基线代码（不携带旧机 `comfy_auth.py` 补丁）：
   ```bash
   git clone https://github.com/Comfy-Org/ComfyUI.git /root/ComfyUI
   git -C /root/ComfyUI checkout b5a432157de6b8884f81104cd02926adf4d597e4
   ```
2. 准备 `/root/miniconda3` 的 Python 3.10 + PyTorch CUDA 环境，参考已同步的依赖锁定清单 [requirements-visual-freeze.txt](../../scripts/cloud_comfyui/requirements-visual-freeze.txt) 安装依赖。
3. 在 **Windows 项目根目录 PowerShell** 推送自研 FLUX 3 合批节点与两份生产 API 工作流：
   ```powershell
   $Target = Read-Host '输入新机 SSH 别名（或 user@host -p port）'
   ssh $Target 'mkdir -p /root/ComfyUI/custom_nodes/TubeAiFolwFluxBatch /root/ComfyUI/user/default/workflows'
   scp .\scripts\cloud_flux\TubeAiFolwFluxBatch\__init__.py "${Target}:/root/ComfyUI/custom_nodes/TubeAiFolwFluxBatch/__init__.py"
   scp .\examples\flux3_klein_production_api.json .\examples\video_ltx2_5_i2v_api1_no_audio.json "${Target}:/root/ComfyUI/user/default/workflows/"
   ```

#### 第 3 步：下载全套模型（约 53.3 GiB）

在新机按第 3.4 节执行一键下载命令（FLUX 3 Klein 10.3 GiB + LTX 2.5 37.0 GiB + 英文 Qwen3-TTS & ForcedAligner ~6.0 GiB）。英文 TTS 与对齐模型也可直接从本地 `models/` 上传：

```powershell
scp -r .\models\Qwen3-TTS-12Hz-1.7B-Base .\models\Qwen3-ForcedAligner-0.6B "${Target}:/root/ComfyUI/models/TTS/"
```

#### 第 4 步：部署独立云配音 ComfyUI（`127.0.0.1:8191`）

1. 在新机建立 `/root/tubeaifolw-narration/` 目录与 `comfy/`（同基线 ComfyUI）、`env/blackwell/{comfy,align}` 环境（参考 [requirements-narration-comfy-freeze.txt](../../scripts/cloud_comfyui/requirements-narration-comfy-freeze.txt) 与 [requirements-narration-align-freeze.txt](../../scripts/cloud_comfyui/requirements-narration-align-freeze.txt)，完整环境搭建细节见 [全新云 GPU 服务器初始化与迁移手册](cloud-gpu-server-initialization.md) 第 4 节）。
2. 在 **Windows 项目根目录 PowerShell** 推送最新配音脚本、Runner 与 Qwen3-TTS 引擎源码：
   ```powershell
   ssh $Target 'mkdir -p /root/tubeaifolw-narration/runners /root/tubeaifolw-narration/state/custom_nodes/TubeAiFolwNarration /root/tubeaifolw-narration/engines/qwen /root/.local/share/tubeaifolw'
   scp .\scripts\cloud_narration\launch.sh "${Target}:/root/tubeaifolw-narration/launch.sh"
   scp .\scripts\cloud_narration\nodes.py "${Target}:/root/tubeaifolw-narration/state/custom_nodes/TubeAiFolwNarration/__init__.py"
   scp .\scripts\cloud_narration\align.py .\scripts\cloud_narration\resident.py `
       .\backend\app\integrations\tts\qwen3_tts_runner.py .\backend\app\integrations\tts\runner_io.py `
       "${Target}:/root/tubeaifolw-narration/runners/"
   scp -r .\runtimes\qwen3-tts\engine\qwen_tts .\runtimes\qwen3-tts\engine\LICENSE "${Target}:/root/tubeaifolw-narration/engines/qwen/"
   scp .\scripts\comfyui_task_cleanup.py "${Target}:/root/.local/share/tubeaifolw/comfyui_task_cleanup.py"
   ssh $Target 'cd /root/tubeaifolw-narration && sed -i "s/\r$//" launch.sh && bash -n launch.sh'
   ```

#### 第 5 步：启动双服务、清理守护进程与本机自检

在新机执行：

```bash
# 1. 启动视觉 ComfyUI（仅回环 8188）
cd /root/ComfyUI && mkdir -p logs
nohup /root/miniconda3/bin/python main.py --listen 127.0.0.1 --port 8188 \
  --disable-xformers --use-pytorch-cross-attention > logs/visual.log 2>&1 < /dev/null &
echo $! > logs/visual.pid

# 2. 启动独立配音 ComfyUI（单卡托管模式，仅回环 8191）
cd /root/tubeaifolw-narration && mkdir -p logs
export NARRATION_GPU_UUID="$(nvidia-smi --query-gpu=uuid --format=csv,noheader)"
export NARRATION_ENV_ROOT="$PWD/env/blackwell"
export NARRATION_PORT=8191
export PYTHONPATH="$NARRATION_ENV_ROOT/audio-packages"
export LD_LIBRARY_PATH="$NARRATION_ENV_ROOT/ffmpeg-lib:/root/miniconda3/lib/python3.10/site-packages/av.libs${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export OMP_NUM_THREADS=4
nohup bash launch.sh --managed-gpu > logs/narration.log 2>&1 < /dev/null &
echo $! > logs/narration.pid

# 3. 启动每小时过期任务清理守护进程（可选）
nohup /usr/bin/python3 -u /root/.local/share/tubeaifolw/comfyui_task_cleanup.py --hourly \
  > /root/.local/share/tubeaifolw/cleanup.log 2>&1 < /dev/null &
```

等待约 15 秒后，在新机验证接口就绪：

```bash
python3 - <<'PY'
import json
from urllib.request import urlopen

for port, path in [(8188, "/system_stats"), (8188, "/object_info/TubeAiFolwFluxPairV1"),
                   (8191, "/tubeaifolw/narration/gpu"), (8191, "/tubeaifolw/narration/readiness")]:
    data = json.load(urlopen(f"http://127.0.0.1:{port}{path}", timeout=10))
    print(port, path, "OK" if data else "EMPTY")
    if port == 8191:
        print(" ", data)
PY
```

确认 `/tubeaifolw/narration/readiness` 返回 `engines["Qwen3-TTS"]: true`、`alignment: true`、`qwen_speed: true`，且 `/tubeaifolw/narration/gpu` 返回新机物理 GPU UUID 与整型 `vram_used_mib`。

---

### 4.4 本地 TubeAiFolw 端配置步骤

1. **结清旧机任务**：等待旧连接（端口 `8189`）所有在途与待归档任务完成，保留旧连接与旧实例不动。
2. **新建图视频 SSH 连接（前端操作）**：
   - 打开「系统设置 → 云 GPU」；
   - 本地端口填写新空闲端口（如 **`8190`**），填写新机 SSH 主机、SSH 端口、用户名和认证方式（密钥或密码）；
   - 点击**核对并信任 SSH 主机指纹**；
   - 远端端口填 `8188`，Token 留空（新机仅回环监听），点击检测并保存。
3. **绑定图片与视频 API 工作流（前端操作）**：

| 工作流类型 | 选择远端文件 | 关键节点与参数绑定 |
| --- | --- | --- |
| **图片（FLUX 3 Klein）** | `flux3_klein_production_api.json` | 自动识别：正向 `4`、负向 `5`、输出 `9`、默认采样 `cfg=1.0, steps=8` |
| **视频（LTX 2.5 I2V）** | `video_ltx2_5_i2v_api1_no_audio.json` | 源图 `395`、提示词 `398:376`、输出 `75`、时长 `398:362`、宽高留空 |

4. **绑定单卡共享调度与云配音**：
   - 先确认已有对应平台的 `compute_connection_id`（优云智算沿用现有连接；其他云平台按 4.2 节先通过 `POST /api/compute/connections` 创建）。
   - 调用 `PUT http://127.0.0.1:<后端端口>/api/cloud-gpu-instances/8190`（带上本地启动令牌或通过本地 `/docs`）：
     ```json
     {
       "compute_connection_id": "<平台连接ID>",
       "instance_id": "<新实例ID>",
       "gpu_uuid": "GPU-<新机物理UUID>",
       "narration_local_port": 18192,
       "narration_remote_port": 8191
     }
     ```
   - 回到「系统设置 → 云 GPU → 单卡调度」，点击新连接 `8190` 的 **「检测并按需启动配音」**，确认提示「配音服务已就绪，GPU 身份已确认」。

---

### 4.5 验收、切换默认连接与回退

1. **最小端到端验收**（在切默认连接前，先指定端口 `8190` / 新实例实测）：
   - **G2 图片**：生成 1 张 FLUX 3 分镜图（确认自动触发或支持 `TubeAiFolwFluxPairV1` 合批）；
   - **G3 视频**：用该图生成 1 段 LTX 2.5 短视频（核对 MP4 分辨率、时长和本地归档）；
   - **G1 配音**：在「配音生成」选择新云 GPU 实例，跑 1 段英文 Qwen3-TTS（核对 WAV 与强制对齐 SRT）；
   - **跨组交接**：观察配音 → 图片 → 视频切换时队列排空且显存回落至 `≤ 2048 MiB`。
2. **正式切换**：在「系统设置 → 云 GPU」将默认视觉连接切换为 `8190`；新建配音计划时选择新云 GPU 实例。
3. **异常处理与回退**：若新机异常，只需将默认视觉连接切回旧端口 `8189`，并将后续配音选回旧实例；所有已提交任务均按原端口与远端 `prompt_id` 独立核对，互不串扰。旧机确认无未归档产物后再手动停机释放。
