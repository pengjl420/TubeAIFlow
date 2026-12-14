"""Start the real engine against a fresh workspace for the browser regression."""

import json
import shutil
import sys
from pathlib import Path
from socket import socket
from threading import Thread
from time import sleep

import uvicorn
from sqlmodel import Session


BACKEND = Path(__file__).resolve().parents[2] / "backend"


def main(workspace: Path, frontend_port: int) -> None:
    sys.path.insert(0, str(BACKEND))
    from app import config

    config.DATABASE_PATH = workspace / "app.db"
    from app import database
    from app.shared import local_access

    # Both CORS and the request guard must recognize this test server only.
    local_access.LOCAL_ORIGINS += (f"http://127.0.0.1:{frontend_port}",)
    from app.main import app
    from app.models.settings import SystemSetting
    from app.run import configure_event_loop

    configure_event_loop()
    database.create_db_and_tables()
    settings = {"workspace_dir": str(workspace)}
    for name in ("ffmpeg", "ffprobe"):
        installed = sorted((BACKEND / "workspace" / "tools" / "ffmpeg").glob(f"*/*/bin/{name}.exe"))
        settings[f"{name}_path"] = shutil.which(name) or (str(installed[-1]) if installed else name)
    with Session(database.engine) as session:
        session.add(SystemSetting(config_json=json.dumps(settings)))
        session.commit()
    config.clear_settings_cache()

    with socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        (workspace / "backend-port").write_text(str(listener.getsockname()[1]), encoding="ascii")
        server = uvicorn.Server(uvicorn.Config(app, timeout_graceful_shutdown=5))

        def wait_for_shutdown() -> None:
            while not (workspace / "stop-engine").is_file():
                sleep(0.2)
            server.should_exit = True

        Thread(target=wait_for_shutdown, daemon=True).start()
        server.run(sockets=[listener])


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(), int(sys.argv[2]))
