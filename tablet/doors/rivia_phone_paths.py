# rivia_phone_paths.py: the phone door's /phone/v1/ route table and door-wide body limit
# (refactor piece 7, PR B: old phone paths removed).
#
# ROUTE_MAP lists every /phone/v1/ route: (path, allowed_methods, handler).
# Only the regrouped turn/, screens/ and settings/ paths (plus login and ping) are registered.
# Every old phone path now answers 404 (for any method, with or without a token).
#
# Door-wide guards:
#   - PhoneBodyLimitMiddleware rejects any request body over 64 KB on /phone/v1/ with
#     413 {"ok": false, "code": "too_large", "error": ...} before the handler runs, except the
#     photo upload route (/phone/v1/turn/image), which keeps its own 4 MB photo limit.
#   - Plain HTTP only, never MCP tools, imports no tool module or fastmcp.
from starlette.responses import JSONResponse

PREFIX = "/phone/v1/"
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
MAX_BODY_BYTES = 64 * 1024  # 65536 bytes (64 KB)

# Plain list of every /phone/v1/ route: (path, allowed_methods, handler).
ROUTE_MAP = (
    # Stay paths
    ("/phone/v1/login", ("POST",), "rivia_auth.app_login"),
    ("/phone/v1/ping", ("GET",), "rivia_ping_app.ping"),
    # turn/: routes that run around each reply and must never hold up a reply
    ("/phone/v1/turn/context", ("GET",), "rivia_turn_app.context"),
    ("/phone/v1/turn/words", ("POST",), "rivia_trust_app.words"),
    ("/phone/v1/turn/reply", ("POST",), "rivia_appraisal_app.reply_copy"),
    ("/phone/v1/turn/image", ("POST",), "rivia_memory_app.image"),
    ("/phone/v1/turn/usage", ("POST",), "rivia_progress_app.usage_post"),
    ("/phone/v1/turn/notifications_note", ("POST",), "rivia_connectors_app.notifications_note"),
    ("/phone/v1/turn/presence", ("POST",), "rivia_connectors_app.presence"),
    ("/phone/v1/turn/sense", ("POST",), "rivia_sense_app.sense"),
    ("/phone/v1/turn/talk", ("POST",), "rivia_connectors_app.talk"),
    # screens/: GET only (cards and lists)
    ("/phone/v1/screens/emotion", ("GET",), "rivia_emotion_app.screen"),
    ("/phone/v1/screens/progress", ("GET",), "rivia_progress_app.screen"),
    ("/phone/v1/screens/progress/usage", ("GET",), "rivia_progress_app.usage_screen"),
    ("/phone/v1/screens/trust", ("GET",), "rivia_trust_app.screen"),
    ("/phone/v1/screens/style", ("GET",), "rivia_style_app.screen"),
    ("/phone/v1/screens/appraisal", ("GET",), "rivia_appraisal_app.screen"),
    ("/phone/v1/screens/toggles", ("GET",), "rivia_toggles_app.screen"),
    ("/phone/v1/screens/memory", ("GET",), "rivia_memory_app.card"),
    ("/phone/v1/screens/memory/items", ("GET",), "rivia_memory_app.items"),
    ("/phone/v1/screens/reading", ("GET",), "rivia_reading_app.screen"),
    ("/phone/v1/screens/connectors", ("GET",), "rivia_connectors_app.screen"),
    ("/phone/v1/screens/connectors/pending", ("GET",), "rivia_connectors_app.pending"),
    ("/phone/v1/screens/connector_rules", ("GET",), "rivia_connectors_app.connector_rules_screen"),
    ("/phone/v1/screens/approvals", ("GET",), "rivia_connectors_app.approvals_screen"),
    ("/phone/v1/screens/agent_jobs", ("GET",), "rivia_agent_jobs_app.screen"),
    ("/phone/v1/screens/blueprints", ("GET",), "rivia_connectors_app.blueprints_screen"),
    ("/phone/v1/screens/speak", ("GET",), "rivia_speak_app.screen"),
    ("/phone/v1/screens/triggers", ("GET",), "rivia_triggers_app.screen"),
    ("/phone/v1/screens/followups", ("GET",), "rivia_followups_app.screen"),
    ("/phone/v1/screens/activity", ("GET",), "rivia_activity_app.screen"),
    ("/phone/v1/screens/places", ("GET",), "rivia_sense_app.screen"),
    ("/phone/v1/screens/import", ("GET",), "rivia_import_app.screen"),
    ("/phone/v1/screens/projects", ("GET",), "rivia_projects_app.screen"),
    ("/phone/v1/screens/notebooks", ("GET",), "rivia_notebooks_app.screen"),
    ("/phone/v1/screens/plugins", ("GET",), "rivia_plugins_app.screen"),
    ("/phone/v1/screens/plugin_builder", ("GET",), "rivia_plugins_app.builder_screen"),
    ("/phone/v1/screens/health", ("GET",), "rivia_health_data_app.screen"),
    ("/phone/v1/screens/email", ("GET",), "rivia_mail_app.screen"),
    ("/phone/v1/screens/research", ("GET",), "rivia_research_app.screen"),
    ("/phone/v1/screens/history", ("GET",), "rivia_history_app.screen"),
    ("/phone/v1/screens/gate", ("GET",), "rivia_gate_app.screen"),
    ("/phone/v1/screens/routines", ("GET",), "rivia_routines_app.screen"),
    # settings/: POST only (Jordan's edits)
    ("/phone/v1/settings/emotion", ("POST",), "rivia_emotion_app.settings"),
    ("/phone/v1/settings/progress", ("POST",), "rivia_progress_app.settings"),
    ("/phone/v1/settings/trust", ("POST",), "rivia_trust_app.settings"),
    ("/phone/v1/settings/trust/feedback", ("POST",), "rivia_trust_app.feedback"),
    ("/phone/v1/settings/trust/skill", ("POST",), "rivia_trust_app.skill"),
    ("/phone/v1/settings/trust/kill", ("POST",), "rivia_trust_app.kill"),
    ("/phone/v1/settings/style", ("POST",), "rivia_style_app.settings"),
    ("/phone/v1/settings/appraisal", ("POST",), "rivia_appraisal_app.settings"),
    ("/phone/v1/settings/toggles", ("POST",), "rivia_toggles_app.settings"),
    ("/phone/v1/settings/memory/item", ("POST",), "rivia_memory_app.item"),
    ("/phone/v1/settings/memory/question", ("POST",), "rivia_memory_app.question"),
    ("/phone/v1/settings/reading", ("POST",), "rivia_reading_app.settings"),
    ("/phone/v1/settings/reading/pattern", ("POST",), "rivia_reading_app.pattern"),
    ("/phone/v1/settings/connectors", ("POST",), "rivia_connectors_app.settings"),
    ("/phone/v1/settings/connectors/confirm", ("POST",), "rivia_connectors_app.confirm"),
    ("/phone/v1/settings/connectors/taint", ("POST",), "rivia_connectors_app.taint"),
    ("/phone/v1/settings/connector_rules", ("POST",), "rivia_connectors_app.connector_rules_settings"),
    ("/phone/v1/settings/connector_rules/suggestion", ("POST",), "rivia_connectors_app.connector_rules_suggestion"),
    ("/phone/v1/screens/jobs", ("GET",), "rivia_connectors_app.jobs_screen"),
    ("/phone/v1/settings/jobs", ("POST",), "rivia_connectors_app.jobs_settings"),
    ("/phone/v1/settings/agent_jobs", ("POST",), "rivia_agent_jobs_app.settings"),
    ("/phone/v1/settings/blueprints", ("POST",), "rivia_connectors_app.blueprints_settings"),
    ("/phone/v1/settings/speak", ("POST",), "rivia_speak_app.settings"),
    ("/phone/v1/settings/triggers", ("POST",), "rivia_triggers_app.settings"),
    ("/phone/v1/settings/followups", ("POST",), "rivia_followups_app.settings"),
    ("/phone/v1/settings/places", ("POST",), "rivia_sense_app.places"),
    ("/phone/v1/settings/wifi", ("POST",), "rivia_sense_app.wifi"),
    ("/phone/v1/settings/import", ("POST",), "rivia_import_app.settings"),
    ("/phone/v1/settings/projects", ("POST",), "rivia_projects_app.settings"),
    ("/phone/v1/settings/notebooks", ("POST",), "rivia_notebooks_app.settings"),
    ("/phone/v1/settings/plugins", ("POST",), "rivia_plugins_app.settings"),
    ("/phone/v1/settings/plugin_builder", ("POST",), "rivia_plugins_app.builder_settings"),
    ("/phone/v1/settings/health", ("POST",), "rivia_health_data_app.settings"),
    ("/phone/v1/settings/email", ("POST",), "rivia_mail_app.settings"),
    ("/phone/v1/settings/research", ("POST",), "rivia_research_app.settings"),
    ("/phone/v1/settings/history", ("POST",), "rivia_history_app.settings"),
    ("/phone/v1/settings/gate", ("POST",), "rivia_gate_app.settings"),
    ("/phone/v1/settings/routines", ("POST",), "rivia_routines_app.settings"),
)

PATHS = frozenset(path for path, _, _ in ROUTE_MAP)

STAY_PATHS = frozenset({
    "/phone/v1/login",
    "/phone/v1/ping",
    "/phone/v1/turn/context",
})

# A full-size import or notebook part, as the app sends it, is bigger than 64 KB once escaped: these two settings
# routes take up to 160 KB (their own text limits stay).
BIG_BODY_PATHS = {
    "/phone/v1/settings/import": 160 * 1024,
    "/phone/v1/settings/notebooks": 160 * 1024,
}

# Photo upload keeps its own 4 MB limit instead of the 64 KB door limit.
IMAGE_PATHS = frozenset({
    "/phone/v1/turn/image",
})


def is_phone_path(path: str) -> bool:
    return isinstance(path, str) and path.startswith(PREFIX)


def methods_for_paths():
    """Return {path: allowed_methods_tuple} derived from ROUTE_MAP."""
    return {path: tuple(methods) for path, methods, _ in ROUTE_MAP}


def only_registered(routes):
    """Return only routes whose path is listed in ROUTE_MAP."""
    return [r for r in routes if getattr(r, "path", None) in PATHS]


async def _too_large(scope, receive, send, limit=MAX_BODY_BYTES):
    await JSONResponse(
        {"ok": False, "code": "too_large", "error": "body is over %d bytes" % limit},
        status_code=413,
    )(scope, receive, send)


class PhoneBodyLimitMiddleware:
    """Enforce the 64 KB request body limit on every /phone/v1/ route before its handler runs.
    Photo uploads (/phone/v1/turn/image) keep their own 4 MB limit."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if not is_phone_path(path) or path in IMAGE_PATHS:
            return await self.app(scope, receive, send)

        limit = BIG_BODY_PATHS.get(path, MAX_BODY_BYTES)
        for k, v in scope.get("headers") or ():
            if k.lower() == b"content-length":
                try:
                    if int(v.decode("ascii").strip()) > limit:
                        return await _too_large(scope, receive, send, limit)
                except (ValueError, UnicodeDecodeError):
                    pass
                break

        chunks = []
        total = 0
        disconnected = False
        while True:
            msg = await receive()
            mtype = msg.get("type")
            if mtype == "http.disconnect":
                disconnected = True
                break
            if mtype != "http.request":
                continue
            chunk = msg.get("body", b"")
            if chunk:
                total += len(chunk)
                if total > limit:
                    return await _too_large(scope, receive, send, limit)
                chunks.append(chunk)
            if not msg.get("more_body", False):
                break

        full = b"".join(chunks)
        replayed = False

        async def replay_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                if disconnected and not full:
                    return {"type": "http.disconnect"}
                return {"type": "http.request", "body": full, "more_body": False}
            if disconnected:
                return {"type": "http.disconnect"}
            return await receive()

        return await self.app(scope, replay_receive, send)
