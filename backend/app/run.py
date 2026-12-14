import asyncio
import os
from pathlib import Path
from typing import BinaryIO

import uvicorn

from app.config import DEFAULT_WORKSPACE_DIR, get_settings
from app.infrastructure.logging_config import configure_logging
from app.shared.local_access import STARTUP_ID


LOCK_PATH = DEFAULT_WORKSPACE_DIR / "backend.lock"


class DesktopServer(uvicorn.Server):
    async def on_tick(self, counter: int) -> bool:
        if counter % 5 == 0 and LOCK_PATH.with_name(f"stop-{os.getpid()}").exists():
            return True
        return await super().on_tick(counter)


def main() -> None:
    lock_file = acquire_instance_lock(LOCK_PATH)
    if lock_file is None:
        print("TubeAiFolw Engine is already running. Stop it before starting another instance.")
        return

    try:
        configure_event_loop()
        settings = get_settings()
        log_path = configure_logging(getattr(settings, "workspace_dir", DEFAULT_WORKSPACE_DIR))
        print(f"TubeAiFolw Engine log: {log_path}")
        port = int(os.environ.get("APP_PORT_OVERRIDE") or settings.app_port)
        if os.environ.get("APP_PORT_OVERRIDE") and (os.name == "nt" or STARTUP_ID):
            stop = LOCK_PATH.with_name(f"stop-{os.getpid()}")
            stop.unlink(missing_ok=True)
            try:
                DesktopServer(uvicorn.Config("app.main:app", host=settings.app_host, port=port, access_log=False, reload=False)).run()
            finally:
                stop.unlink(missing_ok=True)
            return
        uvicorn.run(
            "app.main:app",
            host=settings.app_host,
            port=port,
            # The launcher must own one stable process. Developers can run
            # uvicorn with --reload manually when hot reload is required.
            access_log=False,
            reload=False,
        )
    finally:
        release_instance_lock(lock_file)


def configure_event_loop() -> None:
    """Avoid noisy Proactor socket shutdown errors in the Windows HTTP server."""
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def acquire_instance_lock(path: Path) -> BinaryIO | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = path.open("a+b")
    lock_file.seek(0, os.SEEK_END)
    if lock_file.tell() == 0:
        lock_file.write(b"\n")
        lock_file.flush()
    lock_file.seek(0)

    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, BlockingIOError):
        lock_file.close()
        return None

    lock_file.seek(0)
    lock_file.truncate()
    lock_file.write(str(os.getpid()).encode("ascii"))
    lock_file.flush()
    return lock_file


def release_instance_lock(lock_file: BinaryIO) -> None:
    try:
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(b"\n")
        lock_file.flush()
        lock_file.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock_file.close()


if __name__ == "__main__":
    main()
