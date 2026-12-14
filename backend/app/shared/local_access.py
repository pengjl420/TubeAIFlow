"""Local browser and desktop origins shared by HTTP guards and CORS."""

import hmac
import os
import re

from fastapi import Request

# Consume the launcher's one-time handoff before starting any external tools.
# Both implicit subprocess inheritance and copies of os.environ are then safe.
STARTUP_ID = os.environ.pop("TUBE_STARTUP_ID", "")
_API_TOKEN = os.environ.pop("TUBE_API_TOKEN", "").strip()
_MEDIA_TOKEN = os.environ.pop("TUBE_MEDIA_TOKEN", "").strip()

LOCAL_ORIGINS = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
)
LOOPBACK = {"127.0.0.1", "::1", "localhost"}

_MEDIA = re.compile(
    r"/api/(?:voices/[^/]+/audio|cloud-tts-tests/[^/]+/(?:audio|subtitle)"
    r"|tools/voice-generation/tasks/[^/]+/(?:audio|subtitles|segments/[0-9]+/audio)"
    r"|shot-books/[^/]+/(?:assets/[^/]+/image/[^/]+|media-batches/[^/]+/video"
    r"|(?:shots|assets)/[^/]+/image-jobs/[^/]+/(?:images|videos)/[^/]+))"
)


def is_local_request(request: Request) -> bool:
    origin = request.headers.get("origin")
    return (
        request.url.hostname in LOOPBACK | {"testserver"}
        and request.client is not None
        and request.client.host in LOOPBACK | {"testclient"}
        and (not origin or origin in LOCAL_ORIGINS)
    )


def authenticated(request: Request) -> bool:
    expected = _API_TOKEN
    if not expected or request.url.path == "/api/health":
        return True
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        provided = auth[7:]
    elif request.method in {"GET", "HEAD"} and _MEDIA.fullmatch(request.url.path):
        expected = _MEDIA_TOKEN or expected
        provided = request.query_params.get("api_token", "")
    else:
        return False
    return bool(provided) and hmac.compare_digest(provided.encode(), expected.encode())
