# TubeAiFolw 全新云 GPU 服务器初始化与迁移手册

本手册适用于将 TubeAiFolw 的图视频 ComfyUI 和正式云配音迁到一台新的 **Ubuntu 24.04 x86_64 单卡 RTX 5090** 实例。Windows 本机继续运行 TubeAiFolw 后端、SQLite、SSH 转发和 FFmpeg 归档。实例只运行推理服务。步骤以 2026-12-05 核对的部署为基线。新机的主机名、实例 ID、SSH 端口、主机指纹和 GPU UUID 都要现场读取。

## 2026-12-13 英文配音部署变更

当前实例使用英文 Qwen3-TTS 和 Qwen3-ForcedAligner。下文涉及 IndexTTS、CosyVoice2 的权重、依赖及验收项仅适用于旧部署。迁移当前实例时，在第 3 节的 TTS 打包命令中只保留 `Qwen3-TTS-12Hz-1.7B-Base` 和 `Qwen3-ForcedAligner-0.6B`，保留前者完整的 `speech_tokenizer/` 子目录。两套模型均位于 `/root/ComfyUI/models/TTS/`。

在 `/root/tubeaifolw-narration/` 下部署以下文件。

- 将项目 `runtimes/qwen3-tts/engine/qwen_tts/` 和 LICENSE 放入 `engines/qwen/`。保留 Python 文件和 npz 资源。
- 将 `backend/app/integrations/tts/qwen3_tts_runner.py` 和 `runner_io.py` 放入 `runners/`。按下文部署最新 nodes.py 和 align.py。
- Qwen 配音进程复用 `env/blackwell/align/bin/python` 的 CUDA 依赖。当前实例在 `engines/qwen/` 下将 einops 链接到 blackwell/comfy 的 Python 3.10 包，将 onnxruntime 链接到 miniconda3 的 Python 3.10 包。迁移后检查链接，使用 `PYTHONPATH=engines/qwen env/blackwell/align/bin/python -c 'from qwen_tts import Qwen3TTSModel'` 验证。
- 非原速的英文配音需要更新独立实例的 `scripts/cloud_narration/nodes.py` 并重启配音服务。ComfyUI 环境的 PyAV 需包含 FFmpeg 的 `atempo` 滤镜（已验证 PyAV 17.1.0）。确认 readiness 返回 `qwen_speed: true`。
- 按下文托管模式启动。检查 readiness 返回 `engines["Qwen3-TTS"]` 和 `alignment` 均为 true。在音色中心选择英文和 Qwen3-TTS，使用配音生成页的云 GPU 选项验证 WAV 和 SRT。英文参考原稿可选，留空时仅提取音色向量。

## 给下一次执行的 Codex

用户要求迁移时，按本文件顺序执行并记录每项结果。先确认**目标实例、迁移来源、可用的 SSH 认证以及中转盘位置**。可从旧服务器、经过核验的制品包或项目中已有的公开模型副本准备资产。用平台实例列表和 SSH 连接信息交叉确认目标。遇到来源不明的权重、缺失的引擎快照或无法核对的 SSH 主机指纹时，先完成其他独立步骤，再报告缺项。

把新机验收和应用切换分开执行。旧实例上的未确认提交、云端任务和待下载产物先在旧实例结清。新机验收通过后再为新任务切换默认连接。保留旧 SSH 连接、旧实例、原任务目录和 SQLite。新旧实例的停机、销毁和历史产物清理由用户另行决定。

只迁移下文列出的代码、模型、公开缓存和经过检查的工作流。SSH 私钥、AccessKey、DPAPI 凭证、平台令牌、生产逐字稿、音色参考音频和运行日志留在原信任范围。需要交付到新机的测试音频使用公开样本或用户明确选定的样本。检查两份视觉工作流的提示词、路径和自定义节点字段，替换残留的私有样例和凭证。

## 1. 核对新实例与存储

在优云智算确认实例 ID、区域、可用区、SSH 主机、用户名和端口。首次登录前，从平台或其他可信渠道核对主机密钥指纹。本文的目标目录使用 `/root`，因为当前云配音节点读取固定模型根目录 `/root/ComfyUI/models/TTS`。目标使用其他账号或目录时，先核对并调整节点与部署路径，再执行。

在新机执行：

```bash
uname -m
grep '^VERSION_ID=' /etc/os-release
nvidia-smi --query-gpu=index,name,uuid,driver_version,memory.total,memory.used --format=csv
df -h /root
free -h
for tool in bash python3 tar sha256sum nohup; do command -v "$tool"; done
```

- 已验收的组合是单张 RTX 5090（约 32 GiB）、驱动 `595.80`、Python `3.10.15`、PyTorch `2.10.0+cu130`、torchaudio `2.10.0+cu130`、torchvision `0.25.0+cu130`。更换驱动后执行第 5 节的 CUDA 运算检查。 [NVIDIA CUDA 兼容性](https://docs.nvidia.com/deploy/cuda-compatibility/latest/) · [PyTorch 安装矩阵](https://pytorch.org/get-started/previous-versions/#v2100)
- 当前两份视觉工作流引用的权重合计约 **80 GiB**，TTS 模型约 **11 GiB**，还要存放 Linux Python、运行库和云端生成文件。建议为最终目录预留至少 **150 GiB 可用空间**。中转机或挂载盘另留一份制品的空间；新机如果要同时保留压缩包和解包结果，另加一份制品空间。先核对磁盘再上传。
- 新机至少要允许从管理端建立 SSH。图视频和配音服务在新机分别监听回环 `127.0.0.1:8188`、`127.0.0.1:8191`。Windows 端通过两条 SSH 转发访问。
- 当前基线服务器曾无法解析 PyPI、GitHub 和 PyTorch 下载站。若目标同样离线，把制品准备和依赖下载放到具有网络访问权限的 Linux 中转机。

## 2. 准备目录和迁移清单

```text
/root/miniconda3/                               已验证的 Linux Python/CUDA 基础运行环境
/root/ComfyUI/
  main.py                                      图视频 ComfyUI
  user/default/workflows/                      两份 API JSON
  models/                                      按加载器类别放置实际权重
    TTS/
      IndexTTS/
      Cosyvoice2-Yue-ZoengJyutGaai/
      Qwen3-ForcedAligner-0.6B/
/root/tubeaifolw-narration/
  comfy/                                       独立配音 ComfyUI
  launch.sh
  engines/index/                               与现有 IndexTTS 权重匹配的源码
  engines/cosyvoice/                           含 third_party/Matcha-TTS/matcha
  runners/
  state/custom_nodes/TubeAiFolwNarration/__init__.py
  env/comfy/  env/index/  env/align/             基线兼容层引用的原始依赖目录
  env/blackwell/{comfy,index,cosyvoice,align}/   四个配音解释器
  env/blackwell/audio-packages/                 TorchCodec 0.10.0
  env/blackwell/ffmpeg-lib/                     FFmpeg 动态库链接
  cache/modelscope/hub/pengzhendong/wetext/      离线 FST
  cache/wetextprocessing/                      IndexTTS 规范化缓存
```

图视频和配音基线都报告 ComfyUI `0.43.0`。图视频已验证的上游提交是 `b5a432157de6b8884f81104cd02926adf4d597e4`。当前两份 API 图在实机的 `/object_info` 都能解析，涉及的节点来自 ComfyUI 本体。新机可用该上游提交配合回环监听，沿用应用内 SSH 鉴权。依赖其他工作流时，按实际节点追加经核验的插件与依赖。 [ComfyUI 基线提交](https://github.com/Comfy-Org/ComfyUI/commit/b5a432157de6b8884f81104cd02926adf4d597e4)

### 2.1 从项目上传的部署文件

从当前 TubeAiFolw 仓库取得以下文件。部署时将 shell 脚本写成 LF 换行。

| 仓库内来源 | 相对于 `/root/tubeaifolw-narration/` 的目标 |
|---|---|
| `scripts/cloud_narration/launch.sh` | `launch.sh` |
| `scripts/cloud_narration/nodes.py` | `state/custom_nodes/TubeAiFolwNarration/__init__.py` |
| `scripts/cloud_narration/align.py` | `runners/align.py` |
| `scripts/cloud_narration/resident.py` | `runners/resident.py`（可选，[双模型常驻](comfyui-narration-isolation.md#可选的双模型常驻)） |
| `backend/app/integrations/tts/qwen3_tts_runner.py` | `runners/qwen3_tts_runner.py` |
| `backend/app/integrations/tts/index_tts_runner.py` | `runners/index_tts_runner.py` |
| `backend/app/integrations/tts/cosyvoice_runner.py` | `runners/cosyvoice_runner.py` |
| `backend/app/integrations/tts/runner_io.py` | `runners/runner_io.py` |
| `backend/app/integrations/tts/cantonese_qc.py` | `runners/cantonese_qc.py` |

### 2.2 配音模型与离线缓存

上传三个**完整目录**，保留相对文件名和分片。首选已验收实例的公开模型文件；本地项目有对应完整副本时也可以从 `models/` 取得并校验。

| 模型目录 | 部署就绪检查要求的关键文件 |
|---|---|
| `IndexTTS` | `config.yaml`、`bigvgan_generator.pth`、`gpt.pth`、`bpe.model`、`dvae.pth` |
| `Cosyvoice2-Yue-ZoengJyutGaai` | `cosyvoice2.yaml`、`llm.pt`、`flow.pt`、`hift.pt`、`campplus.onnx`、`speech_tokenizer_v2.onnx`。连同 YAML 引用的 `CosyVoice-BlankEN/` 及其模型和 Tokenizer 一起迁移 |
| `Qwen3-ForcedAligner-0.6B` | `config.json`、`model.safetensors`。同时保留 Tokenizer、词表和预处理配置 |

IndexTTS 和 CosyVoice 的工作源码在基线上的部署目录是无 Git 元数据的快照。优先从已验收服务器保留这两套源码及 Matcha-TTS；项目机器上的候选副本是 `runtimes/index-tts/engine/` 和 `runtimes/cosyvoice/engine/`。使用本机副本或上游来源时，先与已验收版本做内容比对，再跑两种语言的实机验收。记录素材来源和校验值，避免把不同版本的 IndexTTS 权重和源码混用。 [IndexTTS 上游](https://github.com/index-tts/index-tts) · [CosyVoice 上游](https://github.com/QwenAudio/CosyVoice) · [粤语模型](https://huggingface.co/ASLP-lab/Cosyvoice2-Yue-ZoengJyutGaai) · [Qwen3 强制对齐模型](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B)

将下面五个 FST 放入配音根目录的 `cache/modelscope/hub/pengzhendong/wetext/`。源可以是基线实例的同名目录，或项目中 `models/CosyVoice-cache/modelscope/hub/pengzhendong/wetext/` 的公开缓存。IndexTTS 额外保留 `cache/wetextprocessing/` 及随引擎源码保存的规范化缓存。

```text
en/tn/tagger.fst
en/tn/verbalizer.fst
zh/tn/tagger.fst
zh/tn/verbalizer.fst
zh/tn/verbalizer_remove_erhua.fst
```

### 2.3 图视频工作流与权重

将经过检查的 `flux3_klein_production_api.json` 和 `video_ltx2_3_i2v_api1_no_audio.json` 放入 `/root/ComfyUI/user/default/workflows/`。图片生产模板也在项目的 [examples/flux3_klein_production_api.json](../../examples/flux3_klein_production_api.json)。从旧 ComfyUI 的工作流列表取得实际在用的视频 API JSON，保留原文件名和节点。用工作流实际引用作为权威清单。

| 目的路径，相对于 `/root/ComfyUI/models/` | 用途 |
|---|---|
| `diffusion_models/flux3-image-klein-int8-convrot.safetensors` | FLUX 3 Klein |
| `text_encoders/qwen3vl_4b_int8_convrot.safetensors` | 图片文本编码 |
| `vae/flux2-vae.safetensors` | 图片 VAE |
| `checkpoints/ltx2.3/ltx-2.3-22b-distilled.safetensors` | LTX 2.3 主模型 |
| `text_encoders/gemma_3_12B_it.safetensors` | 视频文本编码 |
| `latent_upscale_models/ltx-2.3-spatial-upscaler-x2-1.1.safetensors` | 视频潜空间放大 |
| `loras/ltx2.3/gemma-3-12b-it-abliterated_lora_rank64_bf16.safetensors` | 视频 LoRA |
| `loras/ltx2.3/ltx-2.3-22b-distilled-lora-dynamic_fro09_avg_rank_105_bf16.safetensors` | 视频 LoRA |

旧实例通过 `extra_model_paths.yaml` 和平台的 `/model/` 挂载解析部分权重。不能仅复制旧 `models/` 里的链接名称。获取真实文件后，按上表写入新机的标准目录；如果新机选择挂载独立模型盘，就在新机按实际挂载路径配置 ComfyUI。后续命令会通过 ComfyUI 的解析规则寻找真实源文件。

## 3. 制作并传输可复用的 Linux 制品

优先从已验收 Linux 实例提取制品。在可信 Linux 中转机配置能分别连接旧机与新机的 SSH 别名，或用相同参数的 SSH 主机名。下例的路径在 **中转机** 上，执行前设置 `SOURCE`、`TARGET`、`MIGRATION_DISK`。目录建在空闲盘上。Windows 运行时、`.venv` 和 DPAPI 记录留在 Windows。

```bash
set -euo pipefail
: "${SOURCE:?设置已验收的旧机 SSH 别名}"
: "${TARGET:?设置已核验的新机 SSH 别名}"
: "${MIGRATION_DISK:?设置中转机上的空闲制品目录}"
test "$SOURCE" != "$TARGET"
WORK="$(mktemp -d "$MIGRATION_DISK/tubeaifolw-migration.XXXXXXXX")"
STAGE="$WORK/root"
mkdir -p "$STAGE/ComfyUI/user/default/workflows"

# 视觉服务使用已验收的上游提交，不把旧机的本地鉴权修改打包。
ssh "$SOURCE" 'git -C /root/ComfyUI archive --format=tar b5a432157de6b8884f81104cd02926adf4d597e4' \
  | tar -xf - -C "$STAGE/ComfyUI"

# 保留配音快照及解释器链接。排除下载缓存和可能记载包源的安装历史。
ssh "$SOURCE" 'tar -C /root --exclude=miniconda3/pkgs --exclude=miniconda3/conda-meta/history --exclude=.git --exclude=__pycache__ -cf - \
  miniconda3 \
  tubeaifolw-narration/comfy tubeaifolw-narration/engines \
  tubeaifolw-narration/env/comfy tubeaifolw-narration/env/index tubeaifolw-narration/env/align \
  tubeaifolw-narration/env/blackwell \
  tubeaifolw-narration/cache/wetextprocessing \
  tubeaifolw-narration/cache/modelscope/hub/pengzhendong/wetext/en/tn/tagger.fst \
  tubeaifolw-narration/cache/modelscope/hub/pengzhendong/wetext/en/tn/verbalizer.fst \
  tubeaifolw-narration/cache/modelscope/hub/pengzhendong/wetext/zh/tn/tagger.fst \
  tubeaifolw-narration/cache/modelscope/hub/pengzhendong/wetext/zh/tn/verbalizer.fst \
  tubeaifolw-narration/cache/modelscope/hub/pengzhendong/wetext/zh/tn/verbalizer_remove_erhua.fst' \
  | tar -xf - -C "$STAGE"

mkdir -p "$STAGE/ComfyUI/models/TTS"
ssh "$SOURCE" 'tar -chf - -C /root/ComfyUI/models/TTS IndexTTS Cosyvoice2-Yue-ZoengJyutGaai Qwen3-ForcedAligner-0.6B' \
  | tar -xf - -C "$STAGE/ComfyUI/models/TTS"

for workflow in flux3_klein_production_api.json video_ltx2_3_i2v_api1_no_audio.json; do
  scp "$SOURCE:/root/ComfyUI/user/default/workflows/$workflow" "$STAGE/ComfyUI/user/default/workflows/"
done
printf '制品目录 %s\n' "$WORK"
```

把上表指定的 8 个视觉权重写入同一个制品目录。下面的命令可复用当前基线的 ComfyUI 配置，输出目标相对路径与真实源文件路径。来源变更时先更新这份清单。若解析结果缺项、越出预期模型目录或软链接失效，先定位该模型的可用来源。

```bash
ssh "$SOURCE" 'cd /root/ComfyUI && /root/miniconda3/bin/python -' > "$WORK/visual-models.tsv" <<'PY'
import contextlib
import pathlib
import sys
import folder_paths
from utils.extra_config import load_extra_path_config

with contextlib.redirect_stdout(sys.stderr):
    if pathlib.Path("extra_model_paths.yaml").is_file():
        load_extra_path_config("extra_model_paths.yaml")
spec = {
    "diffusion_models": ["flux3-image-klein-int8-convrot.safetensors"],
    "text_encoders": ["qwen3vl_4b_int8_convrot.safetensors", "gemma_3_12B_it.safetensors"],
    "vae": ["flux2-vae.safetensors"],
    "checkpoints": ["ltx2.3/ltx-2.3-22b-distilled.safetensors"],
    "latent_upscale_models": ["ltx-2.3-spatial-upscaler-x2-1.1.safetensors"],
    "loras": [
        "ltx2.3/gemma-3-12b-it-abliterated_lora_rank64_bf16.safetensors",
        "ltx2.3/ltx-2.3-22b-distilled-lora-dynamic_fro09_avg_rank_105_bf16.safetensors",
    ],
}
roots = [pathlib.Path("/root/ComfyUI/models"), pathlib.Path("/model")]
for category, names in spec.items():
    for name in names:
        path = pathlib.Path(folder_paths.get_full_path_or_raise(category, name)).resolve(strict=True)
        if not path.is_file() or not path.stat().st_size or not any(path.is_relative_to(root) for root in roots):
            raise SystemExit(f"未能确认模型文件 {category}/{name}")
        print(f"{category}/{name}\t{path}")
PY
test "$(wc -l < "$WORK/visual-models.tsv")" -eq 8
while IFS=$'\t' read -r relative source_path; do
  dest="$STAGE/ComfyUI/models/$relative"
  mkdir -p "$(dirname "$dest")"
  scp "$SOURCE:$source_path" "$dest"
  test -s "$dest"
done < "$WORK/visual-models.tsv"
```

阅读制品清单，确认环境目录未混入认证文件或私有包源配置。用校验清单记录本次版本，传输存档可留在经授权的制品盘。以下示例通过 SSH 流式解包到已核验的**新机**，新机无需再放一份大压缩包。若目标已有同名目录，先按目标环境决定保留或备份方式再解包。

```bash
(cd "$STAGE" && find . -type f -print0 | sort -z | xargs -0 sha256sum > "$WORK/SHA256SUMS")
ssh "$TARGET" 'test ! -e /root/ComfyUI && test ! -e /root/tubeaifolw-narration && test ! -e /root/miniconda3'
tar -C "$STAGE" -cf - . | ssh "$TARGET" 'tar --no-same-owner -xf - -C /root'
scp "$WORK/SHA256SUMS" "$TARGET:/root/tubeaifolw-migration.SHA256SUMS"
ssh "$TARGET" 'cd /root && sha256sum -c tubeaifolw-migration.SHA256SUMS --quiet'
```

如果源已下线但有完整制品包，校验后从新机导入同样的目录。若缺少 Linux 运行时，按第 4 节重建。Windows 本机已有且与基线一致的三套模型可用 `scp -r` 分别传到目标的 `/root/ComfyUI/models/TTS/`，随后做内容校验。

### 从 Windows 发布 TubeAiFolw 脚本

在项目根目录的 **PowerShell** 执行。使用核验过的新机 SSH 别名，或者按界面保存的主机、端口、用户名设置 OpenSSH 连接。脚本通过这一步覆盖到新机目标目录。

```powershell
$Target = Read-Host '输入已核验的新机 SSH 别名'
ssh $Target 'mkdir -p /root/tubeaifolw-narration/runners /root/tubeaifolw-narration/state/custom_nodes/TubeAiFolwNarration'
if ($LASTEXITCODE) { throw '创建云端目录失败' }
scp .\scripts\cloud_narration\launch.sh "${Target}:/root/tubeaifolw-narration/launch.sh"
if ($LASTEXITCODE) { throw '上传启动脚本失败' }
scp .\scripts\cloud_narration\nodes.py "${Target}:/root/tubeaifolw-narration/state/custom_nodes/TubeAiFolwNarration/__init__.py"
if ($LASTEXITCODE) { throw '上传配音节点失败' }
scp .\scripts\cloud_narration\resident.py .\scripts\cloud_narration\align.py .\backend\app\integrations\tts\qwen3_tts_runner.py .\backend\app\integrations\tts\index_tts_runner.py `
    .\backend\app\integrations\tts\cosyvoice_runner.py .\backend\app\integrations\tts\runner_io.py `
    .\backend\app\integrations\tts\cantonese_qc.py "${Target}:/root/tubeaifolw-narration/runners/"
if ($LASTEXITCODE) { throw '上传 runner 失败' }
ssh $Target 'cd /root/tubeaifolw-narration && sed -i "s/\r$//" launch.sh && bash -n launch.sh'
if ($LASTEXITCODE) { throw '云端脚本校验失败' }
ssh $Target 'cd /root/tubeaifolw-narration && sha256sum launch.sh state/custom_nodes/TubeAiFolwNarration/__init__.py runners/resident.py runners/align.py runners/qwen3_tts_runner.py runners/index_tts_runner.py runners/cosyvoice_runner.py runners/runner_io.py runners/cantonese_qc.py'
if ($LASTEXITCODE) { throw '读取云端脚本校验值失败' }
```

## 4. 缺少运行时制品时重建依赖

优先使用已验收的 Linux 制品。基线的 `env/blackwell` 会引用 `/root/miniconda3`、同目录下的原始环境和 PyAV 动态库。单独移动其中一个 venv 会留下失效的解释器或动态库链接。

若确实要重建，在与目标匹配的 Linux 环境先安装 Python 3.10，再分别创建视觉、配音 ComfyUI、IndexTTS、CosyVoice2、对齐五个环境。对每个角色单独使用其锁定依赖。可以把每个解释器的 `importlib.metadata` 版本清单和本地 wheel 的 SHA-256 保存到制品盘。遇到同一包既有底层环境版本又有角色覆盖版本时，以该解释器实际导入的版本为准。保持 PyTorch、torchaudio、torchvision 为同一 CUDA 构建。官方 CUDA 13.0 安装命令如下，`ROLE_PY` 指向当前角色的 Linux 解释器。

```bash
: "${ROLE_PY:?设置当前角色的 bin/python}"
"$ROLE_PY" -m pip install torch==2.10.0 torchvision==0.25.0 torchaudio==2.10.0 \
  --index-url https://download.pytorch.org/whl/cu130
```

| 角色 | 已核对的关键依赖 |
|---|---|
| 图视频、配音 ComfyUI | 采用所选 ComfyUI 源码内的 `requirements.txt`，安装时约束 PyTorch 套件。配音节点还需要 SoundFile |
| IndexTTS | 使用匹配源码的推理依赖。已验收的是 `transformers==4.36.2`、`numpy==1.26.4`、`pynini==2.1.7`、`WeTextProcessing==1.3.0`，以及 SoundFile、SentencePiece 和 OmegaConf |
| CosyVoice2 | 使用匹配源码的推理依赖，含 Matcha-TTS。已验收的是 `transformers==4.51.3`、`diffusers==0.29.0`、`numpy==1.26.4`、`onnxruntime-gpu==1.23.2`、`openai-whisper==20250625`、`wetext==0.0.4`、`pyarrow==18.1.0`、`pyworld==0.3.4`、`gdown==5.1.0` |
| 强制对齐 | `qwen-asr==0.0.6`、`transformers==4.57.6`、SoundFile、PyAV |
| 音频解码 | `torchcodec==0.10.0` 配合实际可加载的 FFmpeg **共享库**。基线复用了 `av.libs` 并补齐 FFmpeg SONAME 链接 |

上表是兼容检查表。重建时还需匹配源码的完整依赖及转依赖。例如 `pyworld` 可在匹配的 Linux/Python 平台构建 wheel，编译工具与 Python 头文件放在构建机。验证 CosyVoice 的 ONNX Runtime 能初始化 CUDA provider。新机若由系统提供 FFmpeg 共享库，可按 TorchCodec 的实际加载路径配置；仅具备一个静态 `ffmpeg` 命令时，仍要核对共享库。 [TorchCodec 兼容表](https://github.com/meta-pytorch/torchcodec#compatibility-with-torch-versions)

没有网络时，先在可联网的同架构 Linux 中转机为各角色准备完整 wheelhouse。转移已校验的 wheel 后，使用 `"$ROLE_PY" -m pip install --no-index --find-links /path/to/wheelhouse -r /path/to/role-lock.txt`。先构建没有对应 wheel 的包，再在目标离线安装。重建环境如果使用了不同虚拟环境、FFmpeg 库位置或 ComfyUI 启动器，按实际值修改后续启动参数。

## 5. 新实例预检和启动

先在 **新机** 检查脚本、解释器和 CUDA。下面使用迁移制品的目录布局。CUDA 一次仅测试一个角色。

```bash
set -euo pipefail
cd /root/tubeaifolw-narration
bash -n launch.sh
export NARRATION_GPU_UUID="$(nvidia-smi --query-gpu=uuid --format=csv,noheader)"
export NARRATION_ENV_ROOT="$PWD/env/blackwell"
export PYTHONPATH="$NARRATION_ENV_ROOT/audio-packages"
export LD_LIBRARY_PATH="$NARRATION_ENV_ROOT/ffmpeg-lib:/root/miniconda3/lib/python3.10/site-packages/av.libs${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

for role in comfy index cosyvoice align; do
  "$NARRATION_ENV_ROOT/$role/bin/python" -c '
import sys, torch
assert torch.cuda.is_available() and torch.cuda.device_count() == 1
x = torch.ones(1, device="cuda")
assert (x + 1).item() == 2
print(sys.prefix, torch.__version__, torch.cuda.get_device_name(0))
'
done
"$NARRATION_ENV_ROOT/index/bin/python" -c 'from torchcodec.decoders import AudioDecoder'
"$NARRATION_ENV_ROOT/cosyvoice/bin/python" -c 'import torch, onnxruntime as ort; assert "CUDAExecutionProvider" in ort.get_available_providers(); print(ort.get_available_providers())'
"$NARRATION_ENV_ROOT/align/bin/python" -c 'from qwen_asr import Qwen3ForcedAligner'
```

### 启动图视频服务

在新的 SSH 终端启动图视频服务，沿用服务器默认环境。先核对云端 `8188` 空闲并确认要启动的 ComfyUI 目录。若服务器已提供图视频服务，用第 6 节检测现有进程。新机使用下列独立启动方式，服务只监听回环。

```bash
cd /root/ComfyUI
mkdir -p logs
nohup /root/miniconda3/bin/python main.py --listen 127.0.0.1 --port 8188 \
  --disable-xformers --use-pytorch-cross-attention \
  > logs/visual.log 2>&1 < /dev/null &
echo $! > logs/visual.pid
```

### 启动配音服务

先核对云端 `8191` 空闲，图视频队列已排空。托管入口会核对单卡和 UUID，配音子进程继承设备配置。实例重启后可以直接复用以下启动块。

```bash
cd /root/tubeaifolw-narration
export NARRATION_GPU_UUID="$(nvidia-smi --query-gpu=uuid --format=csv,noheader)"
export NARRATION_ENV_ROOT="$PWD/env/blackwell"
export NARRATION_PORT=8191
export PYTHONPATH="$NARRATION_ENV_ROOT/audio-packages"
export LD_LIBRARY_PATH="$NARRATION_ENV_ROOT/ffmpeg-lib:/root/miniconda3/lib/python3.10/site-packages/av.libs${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export OMP_NUM_THREADS=4
mkdir -p logs
nohup bash launch.sh --managed-gpu > logs/narration.log 2>&1 < /dev/null &
echo $! > logs/narration.pid
```

`nohup` 可以跨 SSH 断开保留进程。实例重启后先确认图视频服务运行。已绑定的标准配音服务可由本地调度自动恢复。平台提供进程托管时，可使用相同的工作目录、环境变量和启动命令建立服务配置。单卡共享实例使用 `--managed-gpu`。直接运行 `bash launch.sh` 会进入 CPU 模式。

## 6. 检查 API 并绑定 TubeAiFolw

在服务器执行下列检查。该命令适用于本手册启动的回环视觉端点。视觉端点若已配置 Bearer 认证，运行时通过可信配置向终端提供可选的 `VISUAL_BEARER_TOKEN`，检查脚本会发送请求头，输出中只显示设备和队列数量。

```bash
python3 - <<'PY'
import json
import os
from urllib.request import Request, urlopen

def query(port, path):
    token = os.environ.get("VISUAL_BEARER_TOKEN") if port == 8188 else None
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    request = Request(f"http://127.0.0.1:{port}{path}", headers=headers)
    with urlopen(request, timeout=10) as response:
        return json.load(response)

for port in (8188, 8191):
    stats = query(port, "/system_stats")
    assert any(device.get("type") == "cuda" for device in stats["devices"]), port
    queue = query(port, "/queue")
    print(port, stats["system"]["comfyui_version"], {key: len(queue[key]) for key in ("queue_running", "queue_pending")})
gpu = query(8191, "/tubeaifolw/narration/gpu")
ready = query(8191, "/tubeaifolw/narration/readiness")
assert gpu.get("gpu_uuid", "").startswith("GPU-") and type(gpu.get("vram_used_mib")) is int
assert ready.get("protocol") == 1 and ready.get("batch_protocol") == 1
assert ready["engines"].get("IndexTTS") and ready["engines"].get("CosyVoice2") and ready.get("alignment")
print(gpu)
print(ready)
PY
```

把 API 返回的 GPU UUID 与新机的 `nvidia-smi` 结果比对。出现连接拒绝则检查 `/root/ComfyUI/logs/visual.log` 或 `/root/tubeaifolw-narration/logs/narration.log`。模型文件存在性和协议检查通过后，继续做真实生成。

1. 在 Windows 的 「系统设置 → 云 GPU 平台」刷新优云智算实例列表。绑定新机实例 ID，与 SSH 主机、端口和 GPU UUID 一起留档。
2. 在「ComfyUI 生成配置」保存新机的**应用内 SSH**图视频连接。新机回环视觉服务可使用应用内 SSH 密码保存连接；视觉服务另有 Bearer 认证时，在这里使用新机的令牌。远端视觉端口填 `8188`。新旧连接并存时为新机分配空闲的本地端口，例如 `8190`。
3. 在「GPU 实例与调度」选中新图视频连接及同一台平台实例，填写**新机物理 GPU UUID**。配音远端端口填 `8191`，本地填空闲端口，例如 `18192`。只有一台实例时可沿用 `8189` 和 `18191`，前提是这两个本地端口尚无其他绑定。
4. 「保存调度配置」→「检测两项服务」。首次绑定如果有已暂停批次，等已提交任务结束并归档即可保存。正在提交、状态不确定、待归档的任务仍要先核对。
5. 针对新连接分别选择已经上传的图片和视频 API 工作流，核对提示词、源图、输出节点和时长绑定。需要时参考 [SSH 连接与工作流配置](comfyui-ssh.md)。先在验收用连接上实测，验收完成后再切换默认生成连接。
6. 重新打开「新建视频计划」。「执行位置」出现新实例的云 GPU 选项。正式中文计划至少 600 字，普通话使用 IndexTTS，粤语使用 CosyVoice2 并提供参考原稿。Windows 应用会在提交时自行传递参考音频和逐字稿。

## 7. 验收、切换和交接

依次完成并保存可核对的结果：

1. **图视频**。用新机工作流生成一张图片，再用该图生成一段短 MP4。核对实际分辨率、视频时长和本地归档路径。
2. **两种配音**。使用公开参考音频分别跑普通话 IndexTTS 和粤语 CosyVoice2。测试稿可从「云配音」入口提交，限制为 300 字符。记录实际 CUDA 设备，核对 WAV 和 SRT，粤语另做试听。正式配音验收则通过「配音生成」提交符合分段要求的计划，确认批次与分段进度、合并 WAV 和对齐结果。
3. **共享调度与恢复**。实际运行时核对图视频和配音不会同时占用 GPU。切换前两个远端队列须排空，TubeAiFolw 释放模型缓存，确认已用显存回到 **2048 MiB 以内**。在测试任务中验证暂停或重启后仍能查询原批次、复用已归档分段。保留云端任务 ID 和本地记录，便于判断是否重复提交。
4. **长稿与交付**。需要验收生产能力时，用授权的至少 20 分钟稿件记录吞吐、失败段、实际 WAV 长度及 SRT 末端时间。带旁白成片用完整分镜批次核对音轨和总时长。短样本通过时，在记录里分别标明实机短测和长稿实测状态。
5. **切换默认连接**。确认新机可生成、下载和归档后，在设置里把新视觉连接设为默认。新配音任务手动选新实例。保留旧任务指向的连接与原文件，旧的云端任务完成后再处理旧实例。

若切换后发现新机异常，把默认视觉连接设回旧机，并将后续配音提交回原执行位置。已经提交的任务继续按原实例和远端任务 ID 核对，再决定是否重试缺失部分。

交接记录保存目标实例 ID、区域、SSH 参数和主机指纹、GPU UUID、驱动和 PyTorch 版本、应用 Schema 版本、两个端口映射、源码版本或校验清单、模型来源、工作流名称、验收任务 ID 和产物路径。令牌和 SSH 密码通过既有凭证渠道交接。当前正式云配音和共享调度分别依赖 Schema v56 和 v55。

| 现象 | 定位方法 |
|---|---|
| 「执行位置」只有本地 | 确认新实例已保存共享调度绑定，重新打开计划抽屉。可在 Windows 本地检查 `Invoke-RestMethod http://127.0.0.1:18080/api/cloud-gpu-instances`，按实际后端端口调整 |
| `8191` 连接拒绝或无批量协议 | 用 `tail -n 80 /root/tubeaifolw-narration/logs/narration.log` 查看启动日志，确认设置了正确的环境根并部署新版节点和 `align.py` |
| 云端可访问，任务仍在等待 GPU | 查两个 `/queue` 和配音 `/tubeaifolw/narration/gpu`。确认使用相同物理 UUID、显存能够释放、调度未处于启停保护状态 |
| `TorchCodec` 或 `libav` 加载失败 | 核对 `PYTHONPATH`、`LD_LIBRARY_PATH` 和动态库链接的真实目标，按第 5 节逐环境验证 |
| 音色可用但字幕失败 | 确认对齐模型和 Tokenizer 完整，查看配音日志与分段错误。正式任务的 WAV 可继续下载，字幕可单独重试 |
| 工作流报模型缺失 | 核对 API JSON 指定的完整文件名和类别。LTX 权重保留 `ltx2.3/` 相对路径。检查挂载或符号链接的目标文件 |

现有服务参数与短稿使用说明见 [云端配音的独立 ComfyUI 环境](comfyui-narration-isolation.md)。平台凭证和启停配置见 [优云智算控制面](compshare-control-plane.md)。

## 配音自动恢复与迁移

本地引擎在已绑定单卡实例准备提交新任务时检查配音服务。即使连续生成同类型视频，配音接口失联也会撤销旧许可，重新检查两个队列、GPU UUID 和显存。没有待调度任务时不会定时启动配音服务。不会自动开机、重启图视频进程、清空队列或重新发送结果未知的任务。

迁移时按本文部署标准目录 `/root/tubeaifolw-narration`、`env/blackwell` 和 `launch.sh`。确认 SSH 用户可以执行 Bash、flock、nvidia-smi 和 nohup，并可写入 logs。更新 SSH 连接、单卡 GPU UUID 和端口绑定。自定义部署路径需先适配启动环境。远端配音端口默认 8191，使用已保存的绑定值。先确认图视频服务可用，再在“单卡调度”点击“检测并按需启动配音”。

自动启动只处理配音接口连接异常。认证失败、GPU 不匹配、图视频队列非空或状态未知时，请先解决对应问题。启动命令通过文件锁串行执行，已有进程或端口被占用时不会强制重启。两次启动至少间隔 30 秒，自动启动在滚动 15 分钟内最多尝试 3 次。手动检测可跳过 15 分钟限制，仍遵守 30 秒间隔。启动后待调度任务会自动复查，空闲时可再次手动检测。持续无响应时查看云端 `logs/narration.log`。处于启停保护的实例须先由平台确认运行，再执行恢复调度，若提示正在启动则待就绪后再恢复。

### 可选的云平台开机钩子

仅在云平台支持一次性开机命令且允许后台进程持续运行时使用。此方式与本地自动恢复共用启动锁和重试记录。在 Windows 仓库根目录运行以下命令，按提示填写新实例真实的单卡 UUID，输出文件须尚不存在。

```powershell
$gpu = Read-Host 'GPU UUID'
backend\.venv\Scripts\python.exe backend\app\integrations\narration_start.py $gpu .\start-narration.sh --port 8191
```

将输出文件上传到云端标准配音目录，在平台的开机命令中配置 `bash /root/tubeaifolw-narration/start-narration.sh`。仅用于开机时队列为空的实例，脚本本身不查询图视频队列。更换显卡或端口后重新生成。该脚本输出启动状态，服务就绪仍以接口检测为准。
