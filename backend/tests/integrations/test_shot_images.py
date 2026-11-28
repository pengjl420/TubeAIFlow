import io
import json
import socket
from threading import Thread
from types import SimpleNamespace
from uuid import uuid4

import httpx
import paramiko
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlmodel import Session, create_engine

from app import database
from app.api import shot_images
from app.database import get_session
from app.integrations import comfyui, ssh_password, ssh_tunnel
from app.main import app
from app.models.shot_book import BookShot, ShotBook
from app.models.shot_image import ShotImageConnection, ShotImageJob
from app.services import shot_image_queue as queue


@pytest.fixture
def setup(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    for model in (ShotBook, BookShot, ShotImageConnection, ShotImageJob):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(ShotBook(id="book", workbook_name="shots.xlsx", project_title="Example", schema_version="1",
                             source_kind="srt", source_name="example", source_sha256="x", aspect_ratio="16:9",
                             style_prompt="film grain", style_negative_prompt="blur"))
        session.add(BookShot(book_id="book", shot_id="s1", shot_order=1, start_ms=0, end_ms=1000,
                             duration_ms=1000, visual_source="generate_image", visual_description="A lighthouse",
                             image_prompt="weathered lighthouse", negative_prompt="rain"))
        session.commit()

    def sessions():
        with Session(engine) as session:
            yield session

    secrets = {}
    monkeypatch.setattr(shot_images, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(queue.credential_store, "store_secret", secrets.__setitem__)
    monkeypatch.setattr(queue.credential_store, "load_secret", lambda key: secrets.get(key, ""))
    monkeypatch.setattr(queue.credential_store, "delete_secret", lambda key: secrets.pop(key, None))
    app.dependency_overrides[get_session] = sessions
    try:
        yield TestClient(app), engine
    finally:
        app.dependency_overrides.pop(get_session)
        engine.dispose()


JOBS = "/api/shot-books/book/shots/s1/image-jobs"
TOKEN = "comfy-test-token"


def mock_http(monkeypatch, callback):
    def client(port, token):
        assert port == 8189
        return httpx.Client(base_url="http://127.0.0.1:8189", transport=httpx.MockTransport(callback),
                            headers={"Authorization": f"Bearer {token}"})

    monkeypatch.setattr(comfyui, "client", client)


def check(api, **extra):
    return api.post("/api/shot-image-connections/check", json={"port": 8189, "token": TOKEN, **extra})


def process(engine):
    with Session(engine) as session:
        return queue.process_next(session)


def test_archives_only_formal_output_and_resumes_download(setup, monkeypatch):
    api, engine = setup
    counts = {"submit": 0, "history": 0, "view": 0}
    png = io.BytesIO()
    Image.new("RGB", (8, 4), "red").save(png, "PNG")

    def remote(request):
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": [{"name": "GPU"}]})
        if request.url.path == "/prompt":
            counts["submit"] += 1
            payload = json.loads(request.content)
            latent = payload["prompt"]["18:6"]["inputs"]
            assert (latent["width"], latent["height"]) == (1280, 720)
            assert payload["prompt"]["18:17"]["inputs"]["value"] == "film grain\n\nweathered lighthouse"
            assert payload["prompt"]["9"]["inputs"]["filename_prefix"] == f"TubeAiFolw/{payload['client_id']}"
            return httpx.Response(200, json={"prompt_id": "remote-1"})
        if request.url.path == "/history/remote-1":
            counts["history"] += 1
            return httpx.Response(200, json={"remote-1": {"status": {"completed": True}, "outputs": {
                "9": {"images": [{"filename": "name #1.png", "subfolder": "TubeAiFolw", "type": "output"}]},
                "preview": {"images": [{"filename": "wrong.png", "type": "temp"}]},
            }}})
        assert request.url.path == "/view"
        assert request.url.params["filename"] == "name #1.png"
        counts["view"] += 1
        if counts["view"] == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=png.getvalue(), headers={"Content-Type": "image/png"})

    mock_http(monkeypatch, remote)
    ensure = []
    monkeypatch.setattr(ssh_tunnel.tunnels, "ensure", lambda port, target: ensure.append((port, target)))
    assert check(api, ssh_host="gpu.example", ssh_user="root", ssh_port=23).status_code == 200
    assert TOKEN not in api.get("/api/shot-image-connections").text
    assert check(api, ssh_host="different.example", ssh_user="root").status_code == 409
    request = {"port": 8189, "request_id": str(uuid4())}
    first = api.post(JOBS, json=request)
    assert first.status_code == 202
    job_id = first.json()["data"]["id"]
    assert api.post(JOBS, json=request).json()["data"]["id"] == job_id
    assert api.post(JOBS, json={**request, "request_id": str(uuid4())}).status_code == 409
    assert process(engine)
    assert api.get(JOBS).json()["data"][0]["prompt_id"] == "remote-1"
    # A fresh database session can query the existing remote job without resubmitting.
    assert process(engine)
    assert process(engine)
    assert api.get(JOBS).json()["data"][0]["status"] == "waiting_download"
    assert api.post(f"{JOBS}/{job_id}/resume").json()["data"]["status"] == "downloading"
    assert process(engine)
    result = api.get(JOBS).json()["data"][0]
    assert result["status"] == "succeeded"
    assert result["images"][0]["width"] == 8
    assert len(result["images"][0]["sha256"]) == 64
    assert api.get(f"{JOBS}/{job_id}/images/01.png").content == png.getvalue()
    assert api.get(f"{JOBS}/{job_id}/images/wrong.png").status_code == 404
    assert counts == {"submit": 1, "history": 1, "view": 2}
    assert all(target.host == "gpu.example" and port == 8189 for port, target in ensure)


def test_ambiguous_submission_never_posts_again(setup, monkeypatch):
    api, engine = setup
    submits = []

    def remote(request):
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"devices": []})
        assert request.url.path == "/prompt"
        submits.append(request)
        raise httpx.ReadTimeout("response lost", request=request)

    mock_http(monkeypatch, remote)
    assert check(api).status_code == 200
    payload = {"port": 8189, "request_id": str(uuid4())}
    bad = api.post(JOBS, json={**payload, "workflow": '{"nodes":[]}'})
    assert bad.status_code == 422
    job_id = api.post(JOBS, json=payload).json()["data"]["id"]
    assert process(engine)
    assert api.get(JOBS).json()["data"][0]["status"] == "submission_unknown"
    assert not process(engine)
    assert len(submits) == 1
    assert api.post(f"{JOBS}/{job_id}/resume").status_code == 409
    assert api.post(f"{JOBS}/{job_id}/resolve-unknown").json()["data"]["status"] == "closed"


def test_restart_preserves_an_interrupted_submission_as_unknown(setup, monkeypatch):
    api, engine = setup
    mock_http(monkeypatch, lambda request: httpx.Response(200, json={"devices": []}))
    assert check(api).status_code == 200
    payload = {"port": 8189, "request_id": str(uuid4())}
    job_id = api.post(JOBS, json=payload).json()["data"]["id"]
    with Session(engine) as session:
        session.get(ShotImageJob, job_id).status = "submitting"
        session.commit()
    monkeypatch.setattr(queue, "engine", engine)
    stop, thread = queue.start_worker()
    stop.set()
    thread.join(5)
    assert not thread.is_alive()
    assert api.get(JOBS).json()["data"][0]["status"] == "submission_unknown"


def test_saved_password_is_private_and_reused_by_worker(setup, monkeypatch):
    api, engine = setup
    attempts = []
    password = "  ssh password  "

    def ensure(port, target, **options):
        attempts.append(options)
        if options.get("password") == "wrong":
            raise ssh_tunnel.TunnelError("SSH 密码认证失败")

    monkeypatch.setattr(ssh_tunnel.tunnels, "ensure", ensure)
    mock_http(monkeypatch, lambda request: httpx.Response(200, json={
        "devices": [{"name": f"GPU {password} {TOKEN}"}],
    }))
    settings = {"ssh_host": "gpu.example", "ssh_user": "root", "ssh_auth": "password"}
    assert check(api, **settings).status_code == 422
    response = check(api, ssh_password=password, **settings)
    assert response.status_code == 200
    assert password not in response.text and TOKEN not in response.text
    connections = api.get("/api/shot-image-connections").json()["data"]
    assert connections[0]["ssh_auth"] == "password"
    assert "ssh_password_credential_id" not in connections[0]
    assert check(api, ssh_password="wrong", **settings).status_code == 422
    assert check(api, token=None, **settings).status_code == 200
    assert attempts[-1] == {"password": password, "verify_password": False}
    with Session(engine) as session, queue.open_connection(session, 8189):
        assert attempts[-1] == {"password": password}
    assert attempts[0] == {"password": password, "verify_password": True}


def test_v32_connection_migrates_without_replacing_saved_token(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'v32.sqlite'}")
    monkeypatch.setattr(database, "engine", engine)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at VARCHAR)")
            connection.exec_driver_sql("INSERT INTO schema_migrations VALUES (?, '')", [(n,) for n in range(1, 33)])
            connection.exec_driver_sql(
                "CREATE TABLE shot_image_connections (port INTEGER PRIMARY KEY, credential_id VARCHAR, "
                "ssh_host VARCHAR, ssh_user VARCHAR, ssh_port INTEGER, remote_port INTEGER)"
            )
            connection.exec_driver_sql(
                "INSERT INTO shot_image_connections VALUES (8189, 'saved-token', 'gpu.example', 'root', 23, 8188)"
            )
        database._apply_migrations()
        with Session(engine) as session:
            row = session.get(ShotImageConnection, 8189)
            assert row.credential_id == "saved-token"
            assert row.ssh_password_credential_id == ""
    finally:
        engine.dispose()


def test_password_tunnel_verifies_host_and_forwards_tcp(tmp_path, monkeypatch):
    key = paramiko.RSAKey.generate(2048)
    received = []

    class Server(paramiko.ServerInterface):
        def check_auth_password(self, username, password):
            return paramiko.AUTH_SUCCESSFUL if (username, password) == ("root", "test password") else paramiko.AUTH_FAILED

        def check_channel_direct_tcpip_request(self, chanid, origin, destination):
            received.append(destination)
            return paramiko.OPEN_SUCCEEDED

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(8)
        ssh_port = listener.getsockname()[1]
        monkeypatch.setattr(ssh_password.Path, "home", lambda: tmp_path)
        hosts = tmp_path / ".ssh" / "known_hosts"
        hosts.parent.mkdir()
        hosts.write_text(f"[127.0.0.1]:{ssh_port} {key.get_name()} {key.get_base64()}\n", encoding="utf-8")

        def serve():
            connection, _ = listener.accept()
            with paramiko.Transport(connection) as transport:
                transport.add_server_key(key)
                transport.start_server(server=Server())
                with transport.accept(8) as channel:
                    channel.settimeout(8)
                    channel.sendall(channel.recv(4096).upper())
                    channel.shutdown_write()

        server = Thread(target=serve, daemon=True)
        server.start()
        client = ssh_password.authenticate("127.0.0.1", ssh_port, "root", "test password")
        tunnel = ssh_password.PasswordTunnel(client, 0, 8188)
        try:
            with socket.create_connection(tunnel.server.server_address, timeout=8) as local:
                local.sendall(b"comfyui tunnel")
                assert local.recv(4096) == b"COMFYUI TUNNEL"
            assert received == [("127.0.0.1", 8188)]
        finally:
            tunnel.close()
            server.join(8)
        assert not server.is_alive()


def test_tunnel_checks_successful_bind_and_only_stops_owned_process(monkeypatch):
    launch = []

    class Process:
        def __init__(self, stderr):
            self.stderr = io.BytesIO(stderr)
            self.code = None

        def poll(self):
            return self.code

        def terminate(self):
            self.code = 1

        def wait(self, timeout=None):
            return self.code

    def spawn(command, **kwargs):
        assert "StrictHostKeyChecking=yes" in command
        assert "127.0.0.1:8189:127.0.0.1:8188" in command
        stderr = b"debug1: Local forwarding listening on 127.0.0.1 port 8189.\n"
        stderr += (b"debug1: channel 0: new port-listener [port listener]\n" if launch else
                   b"bind [127.0.0.1]:8189: Address already in use\n")
        launch.append(Process(stderr))
        return launch[-1]

    monkeypatch.setattr(ssh_tunnel.shutil, "which", lambda name: "ssh")
    monkeypatch.setattr(ssh_tunnel.subprocess, "Popen", spawn)
    manager = ssh_tunnel.TunnelManager()
    target = ssh_tunnel.Target("gpu.example", "root", 23, 8188)
    with pytest.raises(ssh_tunnel.TunnelError, match="端口已占用"):
        manager.ensure(8189, target)
    manager.ensure(8189, target)
    manager.ensure(8189, target)
    assert len(launch) == 2
    assert launch[1].poll() is None
    manager.stop()
    assert launch[1].poll() == 1
