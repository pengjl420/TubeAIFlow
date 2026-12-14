"""Exercise a packaged TubeAiFolw engine using a disposable workspace."""
import http.client
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid


def check(root: Path, data: Path) -> None:
    python = root / ("python/python.exe" if os.name == "nt" else "python/bin/python3.12")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    startup, api, media = (uuid.uuid4().hex for _ in range(3))
    env = dict(os.environ, TUBE_DATA_ROOT=str(data), APP_PORT_OVERRIDE=str(port),
               TUBE_STARTUP_ID=startup, TUBE_API_TOKEN=api, TUBE_MEDIA_TOKEN=media)
    workspace = data / "workspace"

    def get(path, expected=200, token=None, origin="tauri://localhost"):
        headers = {"Origin": origin}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", "/api/" + path, headers=headers)
            response = connection.getresponse()
            assert response.status == expected, (path.partition("?")[0], response.status)
            assert response.getheader("Access-Control-Allow-Origin") == origin
            return json.loads(response.read())
        finally:
            connection.close()

    log = data / "startup.log"
    with log.open("wb") as output:
        child = subprocess.Popen([str(python), "-EsBu", "-X", "utf8", "-m", "app.run"],
                                 cwd=root / "backend", env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 90
            while child.poll() is None and time.monotonic() < deadline:
                try:
                    info = get("health")["data"]
                    assert info["startup_id"] == startup and info["product"] == "TubeAiFolw"
                    break
                except ConnectionRefusedError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("Engine exited or did not become ready")
            get("settings", 401)
            get("settings", token=api)
            get("tools/youtube-downloads/tasks", token=api, origin="http://tauri.localhost")
            get("voices/missing/audio?api_token=" + media, 404)
            get("settings?api_token=" + media, 401)
        finally:
            if child.poll() is None:
                (workspace / f"stop-{child.pid}").touch()
                try:
                    child.wait(timeout=35)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                    raise
    assert child.returncode == 0
    for path in [log, *(workspace / "logs").glob("*.log")]:
        content = path.read_bytes()
        assert api.encode() not in content and media.encode() not in content
    connection = sqlite3.connect(workspace / "app.db")
    try:
        assert connection.execute("SELECT clean FROM list_state WHERE id=1").fetchone() == (1,)
    finally:
        connection.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="TubeAiFolw smoke ") as directory:
        check(Path(sys.argv[1]).resolve(), Path(directory))
    print("Packaged engine startup, authentication, logging and clean shutdown passed.")
