import os
from select import select
from socket import SHUT_WR
from socketserver import BaseRequestHandler, ThreadingTCPServer
from threading import Thread

import paramiko

from app.integrations.ssh_trust import trust_files


class PasswordTunnelError(Exception):
    pass


class _UnknownHostKey(paramiko.RejectPolicy):
    def missing_host_key(self, client, hostname, key):
        raise PasswordTunnelError("SSH 主机指纹未受信任，请在云 GPU 设置中重新验证并核对指纹。")


def authenticate(host: str, port: int, user: str, password: str) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    try:
        for path in trust_files(host, port):
            if path.is_file():
                client.load_system_host_keys(str(path))
        client.set_missing_host_key_policy(_UnknownHostKey())
        client.connect(host, port=port, username=user, password=password, allow_agent=False,
                       look_for_keys=False, timeout=8, banner_timeout=8, auth_timeout=8)
        return client
    except paramiko.BadHostKeyException:
        raise PasswordTunnelError("SSH 主机指纹已变化，请先核对云端实例的指纹。") from None
    except paramiko.AuthenticationException:
        raise PasswordTunnelError("SSH 密码认证失败，请检查用户名和 SSH 登录密码。") from None
    except (OSError, EOFError, paramiko.SSHException):
        raise PasswordTunnelError("无法建立 SSH 密码连接，请检查实例地址、端口和服务状态。") from None
    finally:
        transport = client.get_transport()
        if transport is None or not transport.is_authenticated():
            client.close()


class PasswordTunnel:
    def __init__(self, client: paramiko.SSHClient, local_port: int, remote_port: int):
        self.client = client
        transport = client.get_transport()
        if transport is None or not transport.is_authenticated():
            raise PasswordTunnelError("SSH 密码会话不可用。")
        self.transport = transport
        transport.set_keepalive(20)

        class Forwarder(BaseRequestHandler):
            def handle(self):
                try:
                    with transport.open_channel("direct-tcpip", ("127.0.0.1", remote_port),
                                                self.client_address, timeout=8) as channel:
                        local = self.request
                        readers = [local, channel]
                        local.settimeout(12)
                        channel.settimeout(12)
                        while readers and transport.is_active():
                            ready, _, _ = select(readers, [], [], 1)
                            for source in ready:
                                data = source.recv(65536)
                                if not data:
                                    readers.remove(source)
                                    if source is local:
                                        channel.shutdown_write()
                                    else:
                                        local.shutdown(SHUT_WR)
                                else:
                                    destination = channel if source is local else local
                                    destination.sendall(data)
                except (OSError, EOFError, paramiko.SSHException):
                    return

        class ReusableTCPServer(ThreadingTCPServer):
            allow_reuse_address = os.name != "nt"

        try:
            self.server = ReusableTCPServer(("127.0.0.1", local_port), Forwarder)
        except OSError:
            raise PasswordTunnelError("无法监听本地 SSH 转发端口，请检查端口是否已占用。") from None
        self.server.daemon_threads = True
        self.thread = Thread(target=self.server.serve_forever, name="comfyui-ssh-password", daemon=True)
        self.thread.start()

    def responsive(self) -> bool:
        from paramiko import ChannelException

        try:
            with self.transport.open_session(timeout=4):
                return True
        except ChannelException:
            # A server refusing session channels has nevertheless answered.
            return True
        except (OSError, EOFError, paramiko.SSHException):
            return False

    def is_active(self) -> bool:
        return self.transport.is_active() and self.thread.is_alive()

    def close(self) -> None:
        self.client.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
