"""Fixed SSH operation for the standard single-GPU narration deployment."""

import re
import shlex

# Run under the remote user's bash. Never return remote log content or shell errors.
_SCRIPT = r"""
set -eu
export PATH=/root/miniconda3/bin:$PATH
cd /root/tubeaifolw-narration || { echo missing; exit; }
export NARRATION_ENV_ROOT="$PWD/env/blackwell" NARRATION_PORT="$2"
if [[ ! -r launch.sh || ! -x "$NARRATION_ENV_ROOT/comfy/bin/python" || ! -r comfy/main.py ]]; then
    echo missing; exit
fi
mkdir -p logs
exec 9>logs/narration.lock
command -v flock >/dev/null || { echo environment; exit; }
flock -n 9 || { echo starting; exit; }
export NARRATION_GPU_UUID="$(nvidia-smi --query-gpu=uuid --format=csv,noheader)"
[[ "${NARRATION_GPU_UUID,,}" == "${1,,}" ]] || { echo gpu; exit; }
if [[ -s logs/narration.pid ]]; then
    pid=$(cat logs/narration.pid)
    if [[ "$pid" =~ ^[1-9][0-9]*$ ]] && kill -0 "$pid" 2>/dev/null &&
       [[ "$(readlink /proc/$pid/cwd)" == "$PWD" ]]; then
        echo active; exit
    fi
fi
"$NARRATION_ENV_ROOT/comfy/bin/python" -S -c '
import pathlib, socket, sys
for path in pathlib.Path("/proc").glob("[0-9]*/cmdline"):
    try:
        args = path.read_bytes().split(b"\0")
    except OSError:
        continue
    if b"/root/tubeaifolw-narration/comfy/main.py" in args:
        sys.exit(1)
with socket.socket() as s:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", int(sys.argv[1])))
' "$2" || { echo occupied; exit; }
now=$(date +%s)
state=logs/narration.attempts
if [[ -s "$state" ]]; then
    mapfile -t attempts < "$state"
    for stamp in "${attempts[@]}"; do
        [[ "$stamp" =~ ^[1-9][0-9]{0,11}$ ]] || { echo environment; exit; }
    done
    last=${attempts[-1]}
    if (( now-last < 30 )); then echo cooling; exit; fi
    if [[ "$3" == auto ]] && (( ${#attempts[@]} >= 3 && now-attempts[0] < 900 )); then
        echo limited; exit
    fi
fi
echo "$now" >> "$state"
tail -n 3 "$state" > "$state.tmp"
mv "$state.tmp" "$state"
export PYTHONPATH="$NARRATION_ENV_ROOT/audio-packages"
export LD_LIBRARY_PATH="$NARRATION_ENV_ROOT/ffmpeg-lib:/root/miniconda3/lib/python3.10/site-packages/av.libs${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export OMP_NUM_THREADS=4
nohup bash launch.sh --managed-gpu >>logs/narration.log 2>&1 </dev/null 9>&- &
echo $! > logs/narration.pid
echo starting
"""

MESSAGES = {
    "missing": "未找到标准配音目录、启动脚本或 Blackwell 环境，请检查云端部署。",
    "environment": "配音启动环境异常，请检查 flock 和 logs 目录。",
    "gpu": "云端单卡 GPU UUID 与绑定不符，请检查实例。",
    "active": "配音进程已存在，等待接口就绪。若持续无响应，请检查云端 logs/narration.log。",
    "occupied": "配音端口被占用或已有配音进程，请检查云端服务。",
    "starting": "正在启动云端配音服务，等待就绪。",
    "cooling": "配音进程提前退出，30 秒内不重复启动，请检查云端 logs/narration.log。",
    "limited": "配音服务 15 分钟内已尝试启动 3 次，请检查云端日志后手动重试。",
}


def command(gpu_uuid: str, port: int, manual: bool) -> str:
    if not re.fullmatch(r"GPU-[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", gpu_uuid):
        raise ValueError("GPU UUID 格式错误。")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("配音端口无效。")
    return shlex.join(["bash", "-c", _SCRIPT, "narration", gpu_uuid, str(port), "manual" if manual else "auto"])


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description="导出可选的云端开机启动脚本")
    parser.add_argument("gpu_uuid")
    parser.add_argument("output", type=Path)
    parser.add_argument("--port", type=int, default=8191)
    args = parser.parse_args()
    script = command(args.gpu_uuid, args.port, False)
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        output.write("#!/usr/bin/env bash\n" + script + "\n")
