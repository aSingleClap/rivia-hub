"""Agent job log and Jordan's decisions, behind the phone app token."""
import asyncio
import json

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_agent_jobs as jobs
from rivia_phone_paths import ALL_METHODS


def _error(status, code, message):
    return JSONResponse({"ok": False, "code": code, "error": message}, status_code=status)


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _error(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(await asyncio.to_thread(jobs.screen))
    except Exception as exc:
        return _error(500, "internal", type(exc).__name__)


async def settings(request: Request):
    if request.method != "POST":
        return _error(405, "method_not_allowed", "use POST")
    try:
        body = json.loads(await request.body())
        return JSONResponse(await asyncio.to_thread(jobs.settings, body, door="app_button"))
    except ValueError as exc:
        return _error(400, "bad_job", str(exc))
    except Exception as exc:
        return _error(500, "internal", type(exc).__name__)


def routes():
    return [
        Route("/phone/v1/screens/agent_jobs", screen, methods=ALL_METHODS),
        Route("/phone/v1/settings/agent_jobs", settings, methods=ALL_METHODS),
    ]
