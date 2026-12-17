import os
import re
import time
import shutil
import subprocess
from dataclasses import dataclass
from threading import Event, Lock, Thread

from app.integrations import ssh_password
from app.integrations.ssh_trust import pin_path


class TunnelError(Exception):
    pass


@dataclass(frozen=True)
class Target:
    host: str
    user: str
    port: int
    remote_port: int


_RECLAIMABLE_CGROUP_STATS = frozenset({"active_file", "inactive_file", "slab_reclaimable"})


def _parse_cgroup_memory(raw: bytes) -> tuple[int, int] | None:
    lines = [line.strip() for line in raw.decode("ascii", errors="ignore").splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    try:
        current = int(lines[0])
        limit = int(lines[1])
    except ValueError:
        return None
    if limit <= 0 or not (0 <= current <= limit):
        return None
    reclaimable = 0
    for line in lines[2:]:
        parts = line.split()
        if len(parts) == 2 and parts[0] in _RECLAIMABLE_CGROUP_STATS:
            try:
                value = int(parts[1])
            except ValueError:
                continue
            if value > 0:
                reclaimable += value
    effective = max(0, current - reclaimable)
    return (effective, limit)


class TunnelManager:
    def __init__(self) -> None:
        self._lock = Lock()
        self._port_locks: dict[int, Lock] = {}
        self._clock_offsets: dict[int, float] = {}
        self._generation = 0
        self._processes: dict[int, tuple[Target, subprocess.Popen]] = {}
        self._password_tunnels: dict[int, tuple[Target, ssh_password.PasswordTunnel]] = {}

    def _port_lock(self, local_port: int) -> Lock:
        with self._lock:
            return self._port_locks.setdefault(local_port, Lock())

    def stop_narration_runner(self, port: int, key: str) -> None:
        if not re.fullmatch(r"[a-f0-9]{32}", key):
            return
        with self._lock:
            active = self._password_tunnels.get(port)
        if not active:
            return
        # Only a dedicated runner with this batch's temporary manifest may be stopped.
        command = """python3 - """ + key + """ <<'PY'
import os, pathlib, signal, sys
matches = []
for path in pathlib.Path('/proc').glob('[0-9]*/cmdline'):
    try:
        args = path.read_bytes().split(bytes(1))
        if len(args) < 4 or args[1].split(b'/')[-1] not in (
                b'qwen3_tts_runner.py', b'index_tts_runner.py', b'cosyvoice_runner.py'):
            continue
        manifest = args[args.index(b'--batch-file') + 1]
        if b'/' + sys.argv[1].encode() + b'-' in manifest and manifest.endswith(b'/batch.json'):
            matches.append((path, args))
    except (OSError, ValueError, IndexError):
        continue
if len(matches) == 1:
    path, args = matches[0]
    if path.read_bytes().split(bytes(1)) == args:
        os.kill(int(path.parent.name), signal.SIGTERM)
PY"""
        try:
            with active[1].transport.open_session(timeout=2) as channel:
                channel.settimeout(2)
                channel.exec_command(command)
                channel.recv(1)
        except Exception as exc:
            raise TunnelError("云端配音停止请求未确认") from exc

    def start_narration(self, port: int, gpu_uuid: str, remote_port: int, *, manual=False) -> str:
        from app.integrations import narration_start

        command = narration_start.command(gpu_uuid, remote_port, manual)
        with self._port_lock(port):
            with self._lock:
                password = self._password_tunnels.get(port)
                process = self._processes.get(port)
            try:
                if password and password[0].remote_port == remote_port:
                    with password[1].transport.open_session(timeout=5) as channel:
                        channel.settimeout(10)
                        channel.exec_command(command)
                        with channel.makefile("rb") as stream:
                            result = stream.readline(64)
                elif process and process[0].remote_port == remote_port and process[1].poll() is None:
                    # Keep the tunnel's host key policy, identity and destination.
                    args = list(process[1].args)
                    args.remove("-N")
                    del args[-3:-1]  # -L and the forwarding specification
                    result = subprocess.run(
                        [*args, command], timeout=15, check=True, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    ).stdout
                else:
                    raise TunnelError("配音 SSH 隧道不可用。")
            except Exception:
                raise TunnelError("无法确认配音启动结果，请检查 SSH 执行权限。") from None
        return narration_start.MESSAGES.get(result.strip().decode("ascii", "ignore"),
                                            "配音启动未确认，请检查远端运行环境。")

    def container_memory(self, port: int) -> tuple[int, int] | None:
        with self._lock:
            active = self._password_tunnels.get(port)
        if not active:
            return None
        with active[1].transport.open_session(timeout=2) as channel:
            channel.settimeout(2)
            channel.exec_command(
                "cd /sys/fs/cgroup && cat memory.current memory.max && (cat memory.stat 2>/dev/null || true)"
            )
            with channel.makefile("rb") as stream:
                return _parse_cgroup_memory(stream.read(16384))

    def ensure(self, local_port: int, target: Target, *, password: str | None = None,
               verify_password: bool = False) -> bool:
        with self._port_lock(local_port):
            with self._lock:
                generation = self._generation
                password_tunnel = self._password_tunnels.get(local_port)
                # A laptop may wake with a half-open TCP connection. Paramiko can still
                # report it as active. Check once per tunnel after a clock gap.
                offset = time.time() - time.monotonic()
                previous = self._clock_offsets.get(local_port, offset)
                self._clock_offsets[local_port] = offset
                check_transport = abs(offset - previous) > 10
            if password_tunnel and (not password_tunnel[1].is_active() or
                                    (check_transport and not password_tunnel[1].responsive())):
                with self._lock:
                    if self._password_tunnels.get(local_port) is password_tunnel:
                        del self._password_tunnels[local_port]
                password_tunnel[1].close()
                password_tunnel = None
            with self._lock:
                running = self._processes.get(local_port)
            active = password_tunnel or (running if running and running[1].poll() is None else None)
            if active:
                if active[0] != target:
                    raise TunnelError("此端口已由本应用用于另一条 SSH 隧道。")
                if password is not None and verify_password:
                    self._authenticate(target, password).close()
                return False
            if password is not None:
                client = self._authenticate(target, password)
                try:
                    tunnel = ssh_password.PasswordTunnel(client, local_port, target.remote_port)
                except ssh_password.PasswordTunnelError as exc:
                    client.close()
                    raise TunnelError(str(exc)) from exc
                with self._lock:
                    if self._generation != generation:
                        stopped = True
                    else:
                        stopped = False
                        self._password_tunnels[local_port] = (target, tunnel)
                if stopped:
                    tunnel.close()
                    raise TunnelError("SSH 隧道管理器已停止。")
                return True
            executable = shutil.which("ssh")
            if not executable:
                raise TunnelError("找不到系统 OpenSSH 客户端，请安装 OpenSSH 或使用手动转发。")
            command = [
                executable, "-F", "none", "-v", "-N", "-T", "-p", str(target.port), "-l", target.user,
                "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ExitOnForwardFailure=yes",
                "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3",
                "-L", f"127.0.0.1:{local_port}:127.0.0.1:{target.remote_port}", target.host,
            ]
            pin = pin_path(target.host, target.port)
            if pin.is_file():
                filename = pin.as_posix().replace("%", "%%")
                command[1:1] = ["-o", f'UserKnownHostsFile="{filename}"', "-o", "GlobalKnownHostsFile=none",
                                "-o", "UpdateHostKeys=no"]
            try:
                process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    env={**os.environ, "LC_ALL": "C"}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError as exc:
                raise TunnelError("无法启动系统 OpenSSH 客户端。") from exc
            started = Event()
            reason = []

            def drain() -> None:
                assert process.stderr is not None
                with process.stderr:
                    for line in process.stderr:
                        # OpenSSH announces the listening address before bind().
                        # The port-listener channel exists only after listen() succeeds.
                        if b"[port listener]" in line and b": new " in line:
                            reason.append("ready")
                            started.set()
                        elif b"Host key verification failed" in line or b"REMOTE HOST IDENTIFICATION HAS CHANGED" in line:
                            reason.append("host_key")
                        elif b"Permission denied" in line:
                            reason.append("auth")
                        elif b"Address already in use" in line:
                            reason.append("port")
                started.set()

            Thread(target=drain, name="comfyui-ssh-stderr", daemon=True).start()
            started.wait(9)
            if "ready" not in reason or process.poll() is not None:
                self._stop_process(process)
                messages = {
                    "host_key": "SSH 主机指纹缺失或已变化，请在云 GPU 设置中重新验证并核对指纹。",
                    "auth": "SSH 密钥认证失败，请检查默认密钥或在 SSH 认证方式中选择登录密码。",
                    "port": "本地 SSH 转发端口已占用，请更换端口或选择手动转发。",
                }
                raise TunnelError(next((messages[key] for key in reason if key in messages),
                                       "SSH 连接失败，请检查云实例地址、SSH 端口和密钥。"))
            with self._lock:
                if self._generation != generation:
                    stopped = True
                else:
                    stopped = False
                    self._processes[local_port] = (target, process)
            if stopped:
                self._stop_process(process)
                raise TunnelError("SSH 隧道管理器已停止。")
            return True

    @staticmethod
    def _authenticate(target: Target, password: str):
        try:
            return ssh_password.authenticate(target.host, target.port, target.user, password)
        except ssh_password.PasswordTunnelError as exc:
            raise TunnelError(str(exc)) from exc

    def release(self, local_port: int, target: Target) -> None:
        with self._port_lock(local_port):
            tunnel_to_close = None
            process_to_stop = None
            with self._lock:
                password_tunnel = self._password_tunnels.get(local_port)
                if password_tunnel and password_tunnel[0] == target:
                    tunnel_to_close = password_tunnel[1]
                    del self._password_tunnels[local_port]
                    self._clock_offsets.pop(local_port, None)
                running = self._processes.get(local_port)
                if running and running[0] == target:
                    process_to_stop = running[1]
                    del self._processes[local_port]
                    self._clock_offsets.pop(local_port, None)
            if tunnel_to_close is not None:
                tunnel_to_close.close()
            if process_to_stop is not None:
                self._stop_process(process_to_stop)

    @staticmethod
    def _stop_process(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            tunnels_to_close = [tunnel for _, tunnel in self._password_tunnels.values()]
            self._password_tunnels.clear()
            self._clock_offsets.clear()
            processes_to_stop = [process for _, process in self._processes.values()]
            self._processes.clear()
        for tunnel in tunnels_to_close:
            tunnel.close()
        for process in processes_to_stop:
            self._stop_process(process)


tunnels = TunnelManager()
