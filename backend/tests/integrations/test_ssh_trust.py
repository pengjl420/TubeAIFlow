from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import paramiko

from app.integrations import ssh_trust


class TrustTests(TestCase):
    def test_confirm_rotate_and_isolate_ports(self):
        a, b = [paramiko.RSAKey.generate(2048) for _ in range(2)]
        with TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.object(ssh_trust, "probe", return_value=a) as probe:
            check = ssh_trust.inspect_host
            first = check("gpu", 23)
            self.assertFalse(first["trusted"])
            self.assertEqual(first["previous"], [])
            self.assertFalse(ssh_trust.pin_path("gpu", 23).exists())
            probe.return_value = b
            self.assertFalse(check("gpu", 23, first["approval"])["trusted"])
            probe.return_value = a
            self.assertTrue(check("gpu", 23, first["approval"])["trusted"])
            self.assertTrue(check("gpu", 23)["trusted"])
            self.assertFalse(check("gpu", 22)["trusted"])
            probe.return_value = b
            changed = check("gpu", 23)
            self.assertEqual(changed["previous"], [first["fingerprint"]])
            self.assertTrue(check("gpu", 23, changed["approval"])["trusted"])
            pins = paramiko.HostKeys(str(ssh_trust.pin_path("gpu", 23)))
            self.assertTrue(pins.check("[gpu]:23", b))
            self.assertFalse(pins.check("[gpu]:23", a))

    def test_password_only_sent_to_confirmed_host(self):
        import socket
        from threading import Thread
        from app.integrations import ssh_password

        attempts = []

        class Server(paramiko.ServerInterface):
            def check_auth_password(self, username, password):
                attempts.append(username)
                return paramiko.AUTH_SUCCESSFUL

        host = "127.0.0.1"
        a, b = [paramiko.RSAKey.generate(2048) for _ in range(2)]
        with TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), socket.socket() as listener:
            listener.bind((host, 0))
            listener.listen()
            listener.settimeout(5)
            port = listener.getsockname()[1]

            def serve():
                for key in (a, a, a, a, b):
                    sock, _ = listener.accept()
                    with paramiko.Transport(sock) as transport:
                        transport.add_server_key(key)
                        try:
                            transport.start_server(server=Server())
                        except (EOFError, ConnectionResetError):
                            continue
                        transport.join(3)

            server = Thread(target=serve, daemon=True)
            server.start()
            first = ssh_trust.inspect_host(host, port)
            with self.assertRaises(ssh_password.PasswordTunnelError):
                ssh_password.authenticate(host, port, "unknown", "test")
            self.assertTrue(ssh_trust.inspect_host(host, port, first["approval"])["trusted"])
            ssh_password.authenticate(host, port, "trusted", "test").close()
            with self.assertRaises(ssh_password.PasswordTunnelError):
                ssh_password.authenticate(host, port, "changed", "test")
            server.join(5)
            self.assertEqual(attempts, ["trusted"])
