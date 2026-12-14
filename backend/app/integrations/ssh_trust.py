"""Application pins take precedence over user SSH files for a single endpoint."""
import base64
import hashlib
import socket
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

import paramiko

_lock = Lock()


def endpoint(host: str, port: int) -> str:
    return host if port == 22 else f"[{host}]:{port}"


def pin_path(host: str, port: int) -> Path:
    digest = hashlib.sha256(endpoint(host.lower(), port).encode()).hexdigest()
    return Path.home() / ".tubeaifolw" / "ssh" / digest


def trust_files(host: str, port: int) -> list[Path]:
    pin = pin_path(host, port)
    if pin.is_file():
        return [pin]
    return [Path.home() / ".ssh" / name for name in ("known_hosts", "known_hosts2")]


def probe(host: str, port: int) -> paramiko.PKey:
    with socket.create_connection((host, port), timeout=8) as sock:
        with paramiko.Transport(sock) as transport:
            transport.banner_timeout = 8
            transport.start_client(timeout=10)
            return transport.get_remote_server_key()


def fingerprint(key: paramiko.PKey) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def inspect_host(host: str, port: int, confirmation: str = "") -> dict:
    key = probe(host, port)
    name = endpoint(host, port)
    current = fingerprint(key)
    with _lock:
        known = paramiko.HostKeys()
        for path in trust_files(host, port):
            if path.is_file():
                known.load(str(path))
        previous = sorted({fingerprint(k) for k in (known.lookup(name) or {}).values()})
        if current in previous:
            return {"trusted": True}
        # Bind the approval to both the displayed key and the previous trust state.
        approval = hashlib.sha256(repr((name, current, previous)).encode()).hexdigest()
        if confirmation != approval:
            return {"trusted": False, "algorithm": key.get_name(), "fingerprint": current,
                    "previous": previous, "approval": approval}
        path = pin_path(host, port)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as file:
            file.write(f"{name} {key.get_name()} {key.get_base64()}\n")
        Path(file.name).replace(path)
        return {"trusted": True}
