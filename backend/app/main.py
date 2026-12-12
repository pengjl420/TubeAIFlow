import logging
from time import perf_counter
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlmodel import Session

from app.api import (
    cloud_gpu,
    cloud_tts,
    compute,
    settings,
    shot_books,
    shot_connections,
    shot_images,
    shot_media_batches,
    standard_prompts,
    video_plans,
    video_productions,
    voices,
    voice_generation,
    youtube_downloads,
)
from app.database import create_db_and_tables, engine, mark_shutdown
from app.integrations.ssh_tunnel import tunnels
from app.services import compute_power_scheduler, shot_image_queue, shot_media_delivery
from app.services import youtube_download
from app.services.narration import voice_generation_queue, voice_profile_service
from app.services.narration import cloud_tts as cloud_tts_worker
from app.services.narration import cloud_voice
from app.services.settings import system_settings_service
from app.services.settings import cleanup_service


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    start = perf_counter()
    create_db_and_tables()
    mark_shutdown(False)
    database_ready = perf_counter()
    with Session(engine) as session:
        system_settings_service.migrate_plaintext_secrets(session)
        voice_profile_service.migrate_profile_directories(session)
        voice_profile_service.migrate_profile_language_engines(session)
        youtube_download.recover_tasks(session)
    recovered = perf_counter()
    workers = []
    try:
        workers.append(voice_generation_queue.start_worker())
        workers.append(cloud_tts_worker.start_worker())
        workers.append(cloud_voice.start_worker())
        workers.append(cleanup_service.start_worker())
        workers.append(compute_power_scheduler.start_worker(compute.execute_schedule))
        workers.append(shot_image_queue.start_worker())
        workers.append(shot_media_delivery.start_worker())
        workers.append(youtube_download.start_worker())
        logger.info("Startup ms: database=%.1f recovery=%.1f workers=%.1f",
                    (database_ready-start)*1000, (recovered-database_ready)*1000, (perf_counter()-recovered)*1000)
        yield
    finally:
        for stop, _ in workers:
            stop.set()
        voice_generation_queue.wake_worker()
        await asyncio.to_thread(youtube_download.stop_worker)
        await asyncio.gather(*(asyncio.to_thread(thread.join) for _, thread in workers))
        await asyncio.to_thread(tunnels.stop)
    mark_shutdown(True)


app = FastAPI(title="TubeAiFolw Engine", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def measure_lists(request: Request, call_next):
    if request.url.path not in {"/api/video-productions", "/api/shot-books", "/api/tools/voice-generation/tasks"}:
        return await call_next(request)
    start = perf_counter()
    response = await call_next(request)
    response.headers["Server-Timing"] = f"app;dur={(perf_counter()-start)*1000:.1f}"
    return response


@app.get("/api/list-state")
def list_state():
    from hashlib import sha256
    from app.config import get_settings

    with engine.connect() as connection:
        state = dict(connection.exec_driver_sql(
            "SELECT identity,voice,books,productions FROM list_state WHERE id=1"
        ).mappings().one())
    scope = f"{state.pop('identity')}:{get_settings().workspace_dir}:{engine.url.database}"
    return {"success": True, "data": {**state, "scope": sha256(scope.encode()).hexdigest()}}


@app.get("/api/health")
def health() -> dict:
    return {
        "success": True,
        "data": {
            "status": "ok",
            "product": "TubeAiFolw",
            "engine_version": app.version,
            "mode": "local-web-development",
        },
    }


@app.exception_handler(HTTPException)
async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, dict) else {}
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "error": str(detail.get("error") or exc.detail),
            "code": str(detail.get("code") or f"HTTP_{exc.status_code}"),
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    first = exc.errors()[0] if exc.errors() else {}
    location = ".".join(str(item) for item in first.get("loc", ()))
    message = str(first.get("msg") or "请求参数校验失败")
    return JSONResponse(
        status_code=422,
        content={
            "success": False,
            "error": f"{location}: {message}" if location else message,
            "code": "REQUEST_VALIDATION_FAILED",
        },
    )


@app.exception_handler(Exception)
async def unexpected_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled engine error for %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={
            "success": False,
            "error": "引擎发生未预期错误，请查看本地日志",
            "code": "ENGINE_INTERNAL_ERROR",
        },
    )


app.include_router(compute.router, prefix="/api")
app.include_router(cloud_tts.router, prefix="/api")
app.include_router(cloud_gpu.router, prefix="/api")
app.include_router(settings.router, prefix="/api")
app.include_router(voices.router, prefix="/api")
app.include_router(voice_generation.router, prefix="/api")
app.include_router(video_plans.router, prefix="/api")
app.include_router(video_productions.router, prefix="/api")
app.include_router(shot_books.router, prefix="/api")
app.include_router(shot_connections.router, prefix="/api")
app.include_router(shot_images.router, prefix="/api")
app.include_router(shot_media_batches.router, prefix="/api")
app.include_router(standard_prompts.router, prefix="/api")
app.include_router(youtube_downloads.router, prefix="/api")
