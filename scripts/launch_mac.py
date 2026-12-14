"""macOS local Web launcher; deliberately installs no CUDA/TTS stack."""
from __future__ import annotations

import fcntl
import errno
import hashlib
import json
import os
import platform
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
RUNTIME = ROOT / "runtime" / "mac"
VENV = BACKEND / ".venv-mac"
URL = "http://127.0.0.1:5173"


def run(args: list[str], cwd: Path) -> None:
    subprocess.run(args, cwd=cwd, check=True)


def fingerprint(*paths: Path) -> str:
    digest = hashlib.sha256(sys.version.encode())
    digest.update(str(ROOT).encode())
    for path in paths:
        digest.update(path.read_bytes())
    return digest.hexdigest()


def check_port(port: int, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE:
                    if time.monotonic() < deadline:
                        time.sleep(0.2)
                        continue
                    raise RuntimeError(f"端口 {port} 已被占用，请停止原有服务后重试。") from exc
                raise RuntimeError(f"无法监听本地端口 {port}：{exc}") from exc


def wait_ready(url: str, process: subprocess.Popen, health: bool = False) -> None:
    deadline = time.monotonic() + 90
    # Local requests must not use a system HTTP proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"服务提前退出：{url}")
        try:
            with opener.open(url, timeout=2) as response:
                if response.status == 200:
                    if not health or json.load(response).get("data", {}).get("product") == "TubeAiFolw":
                        return
        except (OSError, ValueError):
            pass
        time.sleep(0.5)
    raise RuntimeError(f"等待服务启动超时：{url}")


def main() -> int:
    if sys.platform != "darwin":
        raise RuntimeError("此启动器仅用于 macOS。")
    RUNTIME.mkdir(parents=True, exist_ok=True)
    stop_file = RUNTIME / "stop.request"
    if "--stop" in sys.argv or "--restart" in sys.argv:
        with (RUNTIME / "launcher.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                stop_file.touch()
                deadline = time.monotonic() + 90
                while True:
                    time.sleep(0.25)
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            stop_file.unlink(missing_ok=True)
                            raise RuntimeError("原启动器仍在退出，请查看原窗口及服务日志。")
        if "--stop" in sys.argv:
            print("Mac 启动器已停止。")
            return 0
    npm = shutil.which("npm")
    if not npm or not shutil.which("node"):
        raise RuntimeError("未找到 Node.js / npm，请安装 Node.js 后重试。")
    if "--check" in sys.argv:
        print(f"Python：{sys.executable}\nNode：{shutil.which('node')}\nnpm：{npm}")
        print(f"macOS {platform.mac_ver()[0]} · {platform.machine()}")
        for tool in ("ffmpeg", "ffprobe", "yt-dlp", "deno", "ssh"):
            print(f"系统 PATH · {tool}：{shutil.which(tool) or '未找到'}")
        print("完整路径和版本请在系统设置中检查。缺少工具时可使用 brew install ffmpeg yt-dlp deno")
        print("环境检查完成（未安装依赖或启动服务）。")
        return 0
    with (RUNTIME / "launcher.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("启动器已在运行，正在打开浏览器；若仍在安装依赖，请等待原窗口完成。")
            webbrowser.open(URL)
            return 0
        stop_file.unlink(missing_ok=True)
        check_port(5173)
        check_port(18080)
        python = VENV / "bin" / "python"
        if not python.exists():
            print("正在创建 macOS Python 环境……", flush=True)
            run([sys.executable, "-m", "venv", str(VENV)], BACKEND)
        requirement = BACKEND / "requirements-core.txt"
        marker = RUNTIME / "backend.sha256"
        signature = fingerprint(requirement, VENV / "pyvenv.cfg")
        if not marker.exists() or marker.read_text() != signature:
            print("正在安装基础后端依赖（首次启动需要联网）……", flush=True)
            run([str(python), "-m", "pip", "install", "-r", str(requirement)], BACKEND)
            marker.write_text(signature)
        marker = RUNTIME / "frontend.sha256"
        signature = fingerprint(FRONTEND / "package.json", FRONTEND / "package-lock.json")
        if not (FRONTEND / "node_modules" / ".bin" / "vite").exists() or not marker.exists() or marker.read_text() != signature:
            print("正在安装前端依赖……", flush=True)
            run([npm, "ci"], FRONTEND)
            marker.write_text(signature)
        if stop_file.exists():
            stop_file.unlink(missing_ok=True)
            return 0
        processes: list[subprocess.Popen] = []
        caffeinate: subprocess.Popen | None = None
        try:
            with (RUNTIME / "backend.log").open("w", encoding="utf-8") as backend_log, (RUNTIME / "frontend.log").open("w", encoding="utf-8") as frontend_log:
                env = {**os.environ, "APP_PORT_OVERRIDE": "18080", "VITE_API_PORT": "18080", "PYTHONUNBUFFERED": "1"}
                processes.append(subprocess.Popen([str(python), "-m", "app.run"], cwd=BACKEND, env=env, stdin=subprocess.DEVNULL, stdout=backend_log, stderr=subprocess.STDOUT, start_new_session=True))
                print("正在启动后端……", flush=True)
                wait_ready("http://127.0.0.1:18080/api/health", processes[0], health=True)
                processes.append(subprocess.Popen([npm, "run", "dev"], cwd=FRONTEND, env=env, stdin=subprocess.DEVNULL, stdout=frontend_log, stderr=subprocess.STDOUT, start_new_session=True))
                wait_ready(URL, processes[1])
                if "--keep-awake" in sys.argv:
                    caffeinate = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                                                  start_new_session=True)
                webbrowser.open(URL)
                print(f"\nTubeAiFolw 已启动：{URL}\n日志：{RUNTIME}\n保持此窗口打开，按 Control+C 停止前后端。", flush=True)
                while not stop_file.exists():
                    if any(process.poll() is not None for process in processes):
                        raise RuntimeError("前端或后端已退出，请检查日志。")
                    time.sleep(1)
        finally:
            stop_file.unlink(missing_ok=True)
            all_processes = [*processes, *([caffeinate] if caffeinate is not None else [])]
            for process in reversed(all_processes):
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass
            shutdown_deadline = time.monotonic() + 30
            for process in all_processes:
                remaining = max(0.0, shutdown_deadline - time.monotonic())
                try:
                    process.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                    process.wait()
            # Wait briefly for child processes in the same process group (e.g. vite spawned by npm) to exit.
            pg_deadline = time.monotonic() + 3
            for process in all_processes:
                while time.monotonic() < pg_deadline:
                    try:
                        os.killpg(process.pid, 0)
                    except (ProcessLookupError, PermissionError):
                        break
                    time.sleep(0.1)
                else:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
    return 0


if __name__ == "__main__":
    for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if sig is not None:
            signal.signal(sig, lambda *_: sys.exit(0))
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已停止 TubeAiFolw。")
    except Exception as exc:
        print(f"\n启动失败：{exc}\n服务日志：{RUNTIME}", file=sys.stderr)
        for name in ("backend.log", "frontend.log"):
            path = RUNTIME / name
            if path.exists():
                print(f"\n{name} 最近输出：\n" + "\n".join(path.read_text(errors="replace").splitlines()[-20:]), file=sys.stderr)
        raise SystemExit(1)
