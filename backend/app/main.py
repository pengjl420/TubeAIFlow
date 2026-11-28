import logging
import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlmodel import Session

from app.api import (
    compute,
    providers,
    settings,
    shot_books,
    shot_images,
    standard_prompts,
    video_plans,
    voices,
    voice_generation,
    visual_styles,
)
from app.database import create_db_and_tables, engine
from app.integrations.ssh_tunnel import tunnels
from app.integrations.image_generation.seedream import bind_builtin_provider_runtimes
from app.services import compute_power_scheduler, shot_image_queue
from app.services.narration import voice_generation_queue, voice_profile_service
from app.services.settings import system_settings_service
from app.services.settings import cleanup_service
from app.services.visual_styles import style_test_queue


logger = logging.getLogger(__name__)
bind_builtin_provider_runtimes()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_db_and_tables()
    with Session(engine) as session:
        system_settings_service.migrate_plaintext_secrets(session)
        voice_profile_service.migrate_profile_directories(session)
        voice_profile_service.migrate_profile_language_engines(session)
    voice_generation_queue.recover_and_start_worker()
    style_test_queue.recover_and_start_worker()
    cleanup_stop, cleanup_thread = cleanup_service.start_worker()
    compute_stop, compute_thread = compute_power_scheduler.start_worker(compute.execute_schedule)
    image_stop, image_thread = shot_image_queue.start_worker()
    merge_stop, merge_thread = shot_image_queue.start_merge_worker()
    try:
        yield
    finally:
        cleanup_stop.set()
        compute_stop.set()
        image_stop.set()
        merge_stop.set()
        await asyncio.gather(*(asyncio.to_thread(thread.join)
                               for thread in (cleanup_thread, compute_thread, image_thread, merge_thread)))
        await asyncio.to_thread(tunnels.stop)


app = FastAPI(title="TubeAiFolw Engine", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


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
app.include_router(providers.router, prefix="/api")
app.include_router(settings.router, prefix="/api")
app.include_router(voices.router, prefix="/api")
app.include_router(voice_generation.router, prefix="/api")
app.include_router(video_plans.router, prefix="/api")
app.include_router(shot_books.router, prefix="/api")
app.include_router(shot_images.router, prefix="/api")
app.include_router(standard_prompts.router, prefix="/api")
app.include_router(visual_styles.router, prefix="/api")
