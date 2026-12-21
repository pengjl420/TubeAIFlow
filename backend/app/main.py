import asyncio
from contextlib import asynccontextmanager
import logging
from time import perf_counter

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlmodel import Session

from app.api import (
    channels,
    cloud_gpu,
    cloud_tts,
    compute,
    settings,
    shot_books,
    shot_connections,
    shot_images,
    shot_media_batches,
    standard_prompts,
    storyboard_tasks,
    publishing,
    video_plans,
    video_productions,
    voices,
    voice_generation,
    youtube_downloads,
)
from app.database import create_db_and_tables, engine, mark_shutdown
from app.infrastructure import process_runner
from app.integrations.ssh_tunnel import tunnels
from app.providers.bootstrap import bootstrap_providers
from app.services import publishing as publishing_service
from app.services import compute_power_scheduler, compute_service, shot_image_queue, shot_media_delivery, storyboard_task_service
from app.services import youtube_download
from app.shared.errors import AppError
from app.shared.local_access import LOCAL_ORIGINS, STARTUP_ID, authenticated, is_local_request
from app.services.narration import voice_generation_queue, voice_profile_service
from app.services.narration import cloud_tts as cloud_tts_worker
from app.services.narration import cloud_voice
from app.services.settings import system_settings_service
from app.services.settings import cleanup_service


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    start = perf_counter()
    bootstrap_providers()
    create_db_and_tables()
    mark_shutdown(False)
    database_ready = perf_counter()
    with Session(engine) as session:
        system_settings_service.migrate_plaintext_secrets(session)
        voice_profile_service.migrate_profile_directories(session)
        voice_profile_service.migrate_profile_language_engines(session)
        youtube_download.recover_tasks(session)
        storyboard_task_service.recover_tasks(session)
        publishing_service.recover()
    recovered = perf_counter()
    workers = []
    try:
        workers.append(voice_generation_queue.start_worker())
        workers.append(cloud_tts_worker.start_worker())
        workers.append(cloud_voice.start_worker())
        workers.append(cleanup_service.start_worker())
        workers.append(compute_power_scheduler.start_worker(compute_service.execute_schedule))
        workers.append(shot_image_queue.start_worker())
        workers.append(shot_media_delivery.start_worker())
        workers.append(youtube_download.start_worker())
        workers.append(storyboard_task_service.start_worker())
        workers.append(storyboard_task_service.start_stage1_worker())
        workers.append(publishing_service.start_worker())
        logger.info("Startup ms: database=%.1f recovery=%.1f workers=%.1f",
                    (database_ready-start)*1000, (recovered-database_ready)*1000, (perf_counter()-recovered)*1000)
        yield
    finally:
        clean = await _stop_workers(workers)
    if clean:
        mark_shutdown(True)


async def _stop_workers(workers) -> bool:
    for stop, _ in workers:
        stop.set()
    voice_generation_queue.wake_worker()
    storyboard_task_service.request_stop()
    publishing_service.request_stop()
    await asyncio.gather(
        asyncio.to_thread(youtube_download.stop_worker),
        asyncio.to_thread(process_runner.cancel_local_workers),
    )
    await asyncio.gather(*(asyncio.to_thread(thread.join, timeout=8.0) for _, thread in workers))
    pending = [thread.name for _, thread in workers if thread.is_alive()]
    await asyncio.to_thread(tunnels.stop)
    if pending:
        logger.warning("Unclean shutdown, workers still active: %s", ", ".join(pending))
    return not pending


app = FastAPI(title="TubeAiFolw Engine", version="0.2.0", lifespan=lifespan)


@app.middleware("http")
async def local_security_guard(request: Request, call_next):
    if not request.url.path.startswith("/api/") or request.method == "OPTIONS":
        return await call_next(request)
    if not is_local_request(request):
        return JSONResponse(
            status_code=403,
            content={"success": False, "error": "仅允许本机 TubeAiFolw 访问此接口", "code": "LOCAL_ACCESS_REQUIRED"},
        )
    if not authenticated(request):
        return JSONResponse(
            status_code=401,
            content={"success": False, "error": "缺少有效的本地访问令牌", "code": "AUTH_TOKEN_REQUIRED"},
        )
    return await call_next(request)


@app.middleware("http")
async def measure_lists(request: Request, call_next):
    if request.url.path not in {"/api/video-productions", "/api/shot-books", "/api/tools/voice-generation/tasks"}:
        return await call_next(request)
    start = perf_counter()
    response = await call_next(request)
    response.headers["Server-Timing"] = f"app;dur={(perf_counter()-start)*1000:.1f}"
    return response


# Register CORSMiddleware after @app.middleware("http") so it wraps outermost
# and attaches CORS headers even when local_security_guard returns 401/403.
app.add_middleware(
    CORSMiddleware,
    allow_origins=LOCAL_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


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
            "mode": "desktop" if STARTUP_ID else "local-web-development",
            "startup_id": STARTUP_ID,
        },
    }


@app.exception_handler(AppError)
async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
    content = {"success": False, "error": exc.message, "code": exc.code}
    if exc.details is not None:
        content["details"] = exc.details
    return JSONResponse(status_code=exc.status_code, content=content)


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
app.include_router(channels.router, prefix="/api")
app.include_router(storyboard_tasks.router, prefix="/api")
app.include_router(publishing.router, prefix="/api")
app.include_router(standard_prompts.router, prefix="/api")
app.include_router(youtube_downloads.router, prefix="/api")
