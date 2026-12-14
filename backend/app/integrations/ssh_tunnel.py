import os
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


class TunnelManager:
    def __init__(self) -> None:
        self._lock = Lock()
        self._processes: dict[int, tuple[Target, subprocess.Popen]] = {}
        self._password_tunnels: dict[int, tuple[Target, ssh_password.PasswordTunnel]] = {}

    def container_memory(self, port: int) -> tuple[int, int] | None:
        with self._lock:
            active = self._password_tunnels.get(port)
        if not active:
            return None
        with active[1].transport.open_session(timeout=2) as channel:
            channel.settimeout(2)
            channel.exec_command("cd /sys/fs/cgroup && cat memory.current memory.max")
            with channel.makefile("rb") as stream:
                used, limit = (int(stream.readline(32)) for _ in range(2))
            return (used, limit) if 0 <= used <= limit else None

    def ensure(self, local_port: int, target: Target, *, password: str | None = None,
               verify_password: bool = False) -> bool:
        with self._lock:
            password_tunnel = self._password_tunnels.get(local_port)
            if password_tunnel and not password_tunnel[1].is_active():
                password_tunnel[1].close()
                del self._password_tunnels[local_port]
                password_tunnel = None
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
                self._password_tunnels[local_port] = (target, tunnel)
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
            self._processes[local_port] = (target, process)
            return True

    @staticmethod
    def _authenticate(target: Target, password: str):
        try:
            return ssh_password.authenticate(target.host, target.port, target.user, password)
        except ssh_password.PasswordTunnelError as exc:
            raise TunnelError(str(exc)) from exc

    def release(self, local_port: int, target: Target) -> None:
        with self._lock:
            password_tunnel = self._password_tunnels.get(local_port)
            if password_tunnel and password_tunnel[0] == target:
                password_tunnel[1].close()
                del self._password_tunnels[local_port]
            running = self._processes.get(local_port)
            if running and running[0] == target:
                self._stop_process(running[1])
                del self._processes[local_port]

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
            for _, tunnel in self._password_tunnels.values():
                tunnel.close()
            self._password_tunnels.clear()
            for _, process in self._processes.values():
                self._stop_process(process)
            self._processes.clear()


tunnels = TunnelManager()
