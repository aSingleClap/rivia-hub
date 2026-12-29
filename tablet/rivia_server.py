# rivia_server.py: RIVIA's MCP server on the tablet (core).
#
# Three doors behind the bearer gate (rivia_auth.py; refactor piece 4):
#   /rivia/v1/mcp    Rivia's tools (app token: `rivia token`, or POST /phone/v1/login with Google), registered
#               from the single tool registry (rivia_registry.py; refactor piece 9): check_myself, my_tools,
#               my_recent_tool_use, plus any enabled core.db tool rows (none today: scheduling went in piece 1,
#               places in piece 2, Dec 6 "Get rid of zones").
#   /hub/v1/mcp      the Server Hub (token from `rivia admin-token`): fixed admin tools, not rows: status,
#               doors, calls and restart (refactor piece 8).
#   /phone/v1/<route>  the phone app's plain HTTP routes (/phone/v1/turn/*, /screens/*, /settings/*, /ping, /login): app token, not tools.
# The old /app/ and /admin/ doors were removed in refactor piece 4, PR B (Dec 2026); those paths now answer 404.
# The Grok bot door (/mcp, ask_bot / check_reply / post_reply) was removed in the core split;
# git tag oauth-bot-archive keeps it.
#
# Scheduling and places are deleted (refactor piece 2, Dec 6); the sign-in check and the Drive backup run without them.
#
# The modules live in core/, doors/, body/, mind/ and memory/ (reorganize, step 2); rivia_paths puts those
# folders on sys.path first, so every `import rivia_x` below finds its module by name.
import rivia_paths; rivia_paths.add()  # noqa: E702,I001  (must stay the first import)
import asyncio
import logging
import sys
import traceback
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from urllib.parse import unquote

from fastmcp import FastMCP

import rivia_tools as tools

app_mcp = FastMCP(
    "rivia-app",
    instructions=("Tools for Rivia, Jordan's assistant. Speak to Jordan in first person and never "
                  "mention tools. " + tools.FAIL_RULE),
)

admin_mcp = FastMCP(
    "rivia-admin",
    instructions=("Admin tools for the Rivia Server Hub on the tablet. Fixed tools, not rows. "
                  + tools.FAIL_RULE),
)

# Refactor piece 2 (Jordan, Dec 6: "All of the scheduling stuff", then "Get rid of zones"): scheduling stopped
# loading in install 1, places in install 4, and install 5 deleted both, with the settings store and the approval
# queue.
SCHEDULING = {"loaded": False, "error": "removed"}

# Which parts loaded on this server instance (read by the hub's status and doors tools).
_LOADED_PHONE_GROUPS: dict[str, bool] = {}
_PHONE_ROUTES_CACHE: list = []
_CONNECTORS_LOADER_ERROR: dict | None = None


def rivia_tool_names():
    """Sorted tool names currently listed on Rivia's door (/rivia/v1/mcp), from the registry."""
    import rivia_registry as registry
    return registry.listed_names()


def phone_route_entries():
    """Sorted unique (path, log_tool) pairs for the routes returned by phone_routes()."""
    routes = list(_PHONE_ROUTES_CACHE) if _PHONE_ROUTES_CACHE else phone_routes()
    by_path = {}
    for r in routes:
        p = getattr(r, "path", None)
        if isinstance(p, str) and p:
            by_path[p] = getattr(r, "_rivia_log_tool", None)
    return sorted(by_path.items())


def loaded_parts():
    """Which phone route groups, Rivia tools and connectors loaded on this server."""
    if not _LOADED_PHONE_GROUPS:
        phone_routes()
    try:
        import rivia_connectors
        connectors_list = rivia_connectors.loaded()
    except Exception:  # noqa: BLE001
        connectors_list = [dict(_CONNECTORS_LOADER_ERROR)] if _CONNECTORS_LOADER_ERROR else []
    if not connectors_list and _CONNECTORS_LOADER_ERROR:
        connectors_list = [dict(_CONNECTORS_LOADER_ERROR)]
    return {
        "phone_groups": sorted(k for k, v in _LOADED_PHONE_GROUPS.items() if v),
        "phone_groups_failed": sorted(k for k, v in _LOADED_PHONE_GROUPS.items() if not v),
        "rivia_tools": rivia_tool_names(),
        "connectors": connectors_list,
    }


def build_doors():
    """Register every tool on the two FastMCP apps. Returns None."""
    global _CONNECTORS_LOADER_ERROR
    import rivia_admin
    import rivia_registry as registry
    _CONNECTORS_LOADER_ERROR = None
    try:
        import rivia_connectors
        rivia_connectors.load_all()
    except KeyboardInterrupt:
        raise
    except BaseException as e:  # noqa: BLE001
        msg = str(e).strip()
        first = msg.splitlines()[0][:200] if msg else ""
        err_text = ("%s: %s" % (type(e).__name__, first)) if first else type(e).__name__
        _CONNECTORS_LOADER_ERROR = {
            "name": "*",
            "label": "Connectors loader",
            "version": None,
            "ok": False,
            "error": err_text,
            "switch": False,
            "tools": [],
            "data_bytes": 0,
        }
        try:
            import rivia_connectors as _rc
            _rc.record_loader_failure(e)
        except BaseException:  # noqa: BLE001
            pass
        print("rivia: connectors loader failed (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
    registry.install_on(app_mcp, door="app")
    rivia_admin.install_on(admin_mcp)


def public_app():
    """Both doors behind the bearer gate. This is what the tunnel points at."""
    import rivia_auth
    build_doors()
    # Mounted by rivia_auth.build_app under /rivia/v1 and /hub/v1, so served at /rivia/v1/mcp and /hub/v1/mcp.
    # Stateless + plain JSON: one POST per call (no session, no event stream), which keeps the clients tiny.
    app_inner = app_mcp.http_app(path="/mcp", stateless_http=True, json_response=True)
    admin_inner = admin_mcp.http_app(path="/mcp", stateless_http=True, json_response=True)

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            try:
                import rivia_own_plugins
                await asyncio.to_thread(rivia_own_plugins.recover_rule_moves)
            except Exception as exc:
                print("rivia: rule move recovery failed (%s)." % type(exc).__name__, file=sys.stderr)
            await stack.enter_async_context(app_inner.lifespan(app))
            await stack.enter_async_context(admin_inner.lifespan(app))
            try:
                import rivia_admin
                rivia_admin.mark_server_started()
            except Exception as e:  # noqa: BLE001
                print("rivia: mark_server_started failed (%s); continuing." % type(e).__name__, file=sys.stderr)
            # The daily Google sign-in check (05:30 ET). It belonged to scheduling's timer; since refactor piece 2 it
            # runs on its own, because the Drive backup needs a healthy sign-in.
            task = None
            import rivia_gcal as gcal
            if gcal.signin_check_enabled():
                task = asyncio.create_task(gcal.signin_check_loop(), name="rivia-signin-check")
            # Her body signals (emotion spec Step 4.2): a task of its own, started after the sign-in check and
            # never inside it, so a broken collector can't stop or delay the sign-in check.
            body_task = start_body_collector()
            # Memory M3: the nightly dream's timer, a task of its own (shadow: writes only dream reports).
            dream_task = start_dream_timer()
            # Builder R1: the generic routine runner, a task of its own (RIVIA_ROUTINES=0 keeps it off).
            routine_task = start_routine_runner()
            # Wave 3: the history timer (nightly cut, only when Jordan chose a length; RIVIA_HISTORY=0 keeps it off).
            history_task = start_history_timer()
            import rivia_embed as embed
            embed_task = asyncio.create_task(
                embed.worker.supervise(embed.MODEL_PATH, embed.THREADS, embed.worker_available),
                name="rivia-embedding")
            index_task = asyncio.create_task(embed.index_loop(), name="rivia-memory-index")
            agent_job_task = asyncio.create_task(agent_job_sweep_loop(), name="rivia-agent-job-sweep")
            try:
                yield
            finally:
                index_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await index_task
                embed_task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await embed_task
                if history_task is not None:
                    history_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await history_task
                agent_job_task.cancel()
                with suppress(asyncio.CancelledError):
                    await agent_job_task
                if routine_task is not None:
                    routine_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await routine_task
                if dream_task is not None:
                    dream_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await dream_task
                if task is not None:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                if body_task is not None:
                    body_task.cancel()
                    # A collector that already died must not break shutdown (its error was printed when it died).
                    with suppress(asyncio.CancelledError, Exception):
                        await body_task

    phone = phone_routes()
    gated = rivia_auth.build_app(lifespan=lifespan, app_mcp=app_inner, admin_mcp=admin_inner,
                                 extra_routes=phone)
    # The webhook address (POST /hook/v1/<secret>) sits outside the bearer gate: only that exact prefix, answered by
    # rivia_hook_app and nothing else (its header says why no other route can skip sign-in through it).
    import rivia_hook_app
    import rivia_triggers
    rivia_triggers.load_hooks()   # the known address hashes go into memory once, at start
    return rivia_hook_app.wrap(gated)


def phone_routes():
    """All plain HTTP phone routes (/phone/v1/<route>), never MCP tools.
    Only the regrouped turn/, screens/ and settings/ paths (plus ping) are registered;
    old phone paths were removed in refactor piece 7 PR B."""
    import rivia_phone_paths as phone_paths
    base = (ping_routes() + turn_routes() + emotion_routes() + progress_routes() + trust_routes() + style_routes()
            + appraisal_routes() + toggles_routes() + memory_routes() + connectors_routes() + reading_routes()
            + speak_routes() + triggers_routes() + followups_routes() + activity_routes() + sense_routes() + wave2_routes())
    routes = phone_paths.only_registered(base)
    _PHONE_ROUTES_CACHE[:] = routes
    return routes


async def agent_job_sweep_loop():
    while True:
        try:
            import rivia_agent_jobs
            await asyncio.to_thread(rivia_agent_jobs.sweep)
            await asyncio.to_thread(rivia_agent_jobs.reconcile_switch)
        except Exception as exc:
            print("rivia: agent job sweep failed (%s)" % type(exc).__name__, file=sys.stderr)
        await asyncio.sleep(60)


def start_history_timer():
    """Wave 3: the nightly history pass, a task of its own. If it fails to load, the server carries on."""
    try:
        import rivia_history
        if rivia_history.loop_enabled():
            return asyncio.create_task(rivia_history.loop(), name="rivia-history")
    except Exception as e:  # noqa: BLE001
        print("rivia: history timer did not start (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
    return None


def start_dream_timer():
    """The nightly dream's timer (Memory spec M3, Dec 4): checks once a minute whether tonight's dream is due (03:30
    New York, waiting while Jordan chats, never after 05:00) and runs it in a worker thread. Shadow: it writes only
    dream reports to memory.db. RIVIA_DREAM=0 keeps it from starting. If it fails to load, the server carries on."""
    try:
        import rivia_dream
        if not rivia_dream.loop_enabled():
            return None
        t = asyncio.create_task(rivia_dream.loop(), name="rivia-dream")
        t.add_done_callback(lambda t: None if t.cancelled() or t.exception() is None else print(
            "rivia: dream timer stopped (%s); everything else keeps running." % type(t.exception()).__name__,
            file=sys.stderr))
        return t
    except Exception as e:  # noqa: BLE001
        print("rivia: dream timer did not start (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return None


def start_routine_runner():
    """The generic routine runner (Builder R1): checks once a minute whether any switched-on routine is due
    (New York time) and runs it in a worker thread. RIVIA_ROUTINES=0 keeps it from starting. If it fails to
    load, the server carries on."""
    try:
        import rivia_routines
        if not rivia_routines.loop_enabled():
            return None
        t = asyncio.create_task(rivia_routines.loop(), name="rivia-routines")
        t.add_done_callback(lambda t: None if t.cancelled() or t.exception() is None else print(
            "rivia: routine runner stopped (%s); everything else keeps running." % type(t.exception()).__name__,
            file=sys.stderr))
        return t
    except Exception as e:  # noqa: BLE001
        print("rivia: routine runner did not start (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return None


def start_body_collector():
    """The minute loop (rivia_body_collect) as its own background task, or None when nothing it runs is allowed or it
    fails to load. Since the switches (Nov 24) the loop is split from Layer 4: it keeps ticking while Layer 4's reads
    (RIVIA_BODY_COLLECTOR), Step 5 (RIVIA_PLAN_SHADOW) or Step 6 (RIVIA_TRUST_SHADOW) may run, and each tick runs only
    the parts that are on. It writes only body.db and never imports the Google or sign-in code (its test checks); if
    it fails to load, the server and the sign-in check carry on without it. Jordan, Nov 22: "As long as the
    connector doesn't sign me out then that's fine"."""
    try:
        import rivia_body_collect
        if not rivia_body_collect.loop_enabled():
            return None
        t = asyncio.create_task(rivia_body_collect.loop(), name="rivia-body-collector")
        t.add_done_callback(_body_collector_ended)
        return t
    except Exception as e:  # noqa: BLE001
        print("rivia: body collector did not start (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return None


def _body_collector_ended(t):
    """If the collector's loop ever ends on an error, say so once in server.log. It isn't restarted until the next
    server start; the sign-in check and the doors are not affected."""
    if not t.cancelled() and t.exception() is not None:
        print("rivia: body collector stopped (%s); everything else keeps running." % type(t.exception()).__name__,
              file=sys.stderr)


def appraisal_routes():
    """The app's layer 3 card (GET /phone/v1/screens/appraisal, POST /phone/v1/settings/appraisal, emotion spec Step 3.9)
    and the copy of her finished typed replies (POST /phone/v1/turn/reply): what just happened and how far it moved her
    (live since Nov 26: Step 3's pushes move her real mood; these routes only read it), the shadow rewording with its
    fact check, and the Layer 3 values. Plain routes behind the app token, never MCP tools, so Gemini can't see or call
    them. If they fail to load, the server keeps serving without them."""
    try:
        import rivia_appraisal_app
        out = [_logged_route(r, "app_appraisal", "route.appraisal") for r in rivia_appraisal_app.routes()]
        _LOADED_PHONE_GROUPS["appraisal"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["appraisal"] = False
        print("rivia: layer 3 card did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def toggles_routes():
    """The layer and piece switches (GET /phone/v1/screens/toggles, POST /phone/v1/settings/toggles, Nov 24: "Toggles
    first"). Plain routes behind the app token, never MCP tools, so Gemini can't see or call them. If they fail to load,
    the server keeps serving without them."""
    try:
        import rivia_toggles_app
        out = [_logged_route(r, "app_toggles", "route.toggles") for r in rivia_toggles_app.routes()]
        _LOADED_PHONE_GROUPS["toggles"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["toggles"] = False
        print("rivia: layer switches did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def speak_routes():
    try:
        import rivia_speak_app
        out = [_logged_route(r, "app_speak", "route.speak") for r in rivia_speak_app.routes()]
        _LOADED_PHONE_GROUPS["speak"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["speak"] = False
        print("rivia: speaking-up settings did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


# Wave 2: (group, module, call-log tool, call-log action). Each group loads on its own; a failure drops only that group.
_WAVE2_GROUPS = (
    ("import", "rivia_import_app", "app_import", "route.import"),
    ("projects", "rivia_projects_app", "app_projects", "route.projects"),
    ("notebooks", "rivia_notebooks_app", "app_notebooks", "route.notebooks"),
    ("plugins", "rivia_plugins_app", "app_plugins", "route.plugins"),
    ("health_data", "rivia_health_data_app", "app_health_data", "route.health"),
    ("mail", "rivia_mail_app", "app_mail", "route.mail"),
    ("research", "rivia_research_app", "app_research", "route.research"),
)

# Wave 3: the same shape. History delete (app door only) and the routines screen with its trigger pairing.
_WAVE3_GROUPS = (
    ("history", "rivia_history_app", "app_history", "route.history"),
    ("routines", "rivia_routines_app", "app_routines", "route.routines"),
    ("gate", "rivia_gate_app", "app_gate", "route.gate"),
)


def wave2_routes():
    """Wave 2 app routes (screens and settings, app door only): import, projects, notebooks, plugins, health data,
    email, research. Wave 3 adds history and routines. Never MCP tools."""
    out = []
    for group, module, tool, action in _WAVE2_GROUPS + _WAVE3_GROUPS:
        try:
            mod = __import__(module)
            out.extend(_logged_route(r, tool, action) for r in mod.routes())
            _LOADED_PHONE_GROUPS[group] = True
        except Exception as e:  # noqa: BLE001
            _LOADED_PHONE_GROUPS[group] = False
            print("rivia: %s routes did not load (%s); everything else keeps running." % (group, type(e).__name__),
                  file=sys.stderr)
    return out


def triggers_routes():
    """Dec 19 (context awareness A2): GET /phone/v1/screens/triggers, POST /phone/v1/settings/triggers (app only)."""
    try:
        import rivia_triggers_app
        out = [_logged_route(r, "app_triggers", "route.triggers") for r in rivia_triggers_app.routes()]
        _LOADED_PHONE_GROUPS["triggers"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["triggers"] = False
        print("rivia: triggers did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def followups_routes():
    """Wave 1 (T157): GET /phone/v1/screens/followups, POST /phone/v1/settings/followups (app only)."""
    try:
        import rivia_followups_app
        out = [_logged_route(r, "app_followups", "route.followups") for r in rivia_followups_app.routes()]
        _LOADED_PHONE_GROUPS["followups"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["followups"] = False
        print("rivia: followups did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def activity_routes():
    """Wave 1 (T160): GET /phone/v1/screens/activity (app only, read-only)."""
    try:
        import rivia_activity_app
        out = [_logged_route(r, "app_activity", "route.activity") for r in rivia_activity_app.routes()]
        _LOADED_PHONE_GROUPS["activity"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["activity"] = False
        print("rivia: activity did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def sense_routes():
    """Dec 19 (context Phase B): POST /phone/v1/turn/sense, GET /phone/v1/screens/places, POST
    /phone/v1/settings/places, POST /phone/v1/settings/wifi (app only)."""
    try:
        import rivia_sense_app
        out = [_logged_route(r, "app_sense", "route.sense") for r in rivia_sense_app.routes()]
        _LOADED_PHONE_GROUPS["sense"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["sense"] = False
        print("rivia: sensing did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def memory_routes():
    """The Memory Suite screen (GET /phone/v1/screens/memory, GET /phone/v1/screens/memory/items,
    POST /phone/v1/settings/memory/item, POST /phone/v1/settings/memory/question, POST /phone/v1/turn/image; Memory spec
    M2, Dec 3): whether Layer 9 is logging, and counts only. Plain routes behind the app token, never MCP tools. If they
    fail to load, the server keeps serving without them."""
    try:
        import rivia_memory_app
        out = [_logged_route(r, "app_memory", "route.memory") for r in rivia_memory_app.routes()]
        _LOADED_PHONE_GROUPS["memory"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["memory"] = False
        print("rivia: memory suite route did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def ping_routes():
    """The phone's server check (GET /phone/v1/ping, refactor piece 5): installed commit, start time, switches,
    mounted /phone/v1/ routes and the late-copy limit. Plain route behind the app token, never an MCP tool.
    If it fails to load, the server keeps serving without it."""
    try:
        import rivia_ping_app
        out = [_logged_route(r, "app_ping", "route.ping") for r in rivia_ping_app.routes()]
        _LOADED_PHONE_GROUPS["ping"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["ping"] = False
        print("rivia: ping route did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def turn_routes():
    """The phone's combined before-reply context (GET /phone/v1/turn/context, refactor piece 6): mood line, style,
    caution, permissions and memory in one call. Plain route behind the app token, never an MCP tool. If it fails to
    load, the server keeps serving without it."""
    try:
        import rivia_turn_app
        out = [_logged_route(r, "app_turn", "route.turn") for r in rivia_turn_app.routes()]
        _LOADED_PHONE_GROUPS["turn"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["turn"] = False
        print("rivia: turn route did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def emotion_routes():
    """The app's emotion button (GET /phone/v1/screens/emotion, POST /phone/v1/settings/emotion, emotion spec Step 1.5):
    plain routes behind the app token, never MCP tools, so they are never in Gemini's tool list. If they fail to load,
    the server keeps serving without them."""
    try:
        import rivia_emotion_app
        out = [_logged_route(r) for r in rivia_emotion_app.routes()]
        _LOADED_PHONE_GROUPS["emotion"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["emotion"] = False
        print("rivia: emotion button did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []



def progress_routes():
    """The app's layer 5 editor (GET /phone/v1/screens/progress, POST /phone/v1/settings/progress,
    GET /phone/v1/screens/progress/usage, POST /phone/v1/turn/usage, emotion spec Step 5.7): Jordan adjusts Step 5's
    values (goals, scores, weights, mood pull), each at its own step. Plain routes behind the app token like the emotion
    button, never MCP tools, so Gemini can't see or call them. If they fail to load, the server keeps serving without
    them."""
    try:
        import rivia_progress_app
        out = [_logged_route(r, "app_progress", "route.progress") for r in rivia_progress_app.routes()]
        _LOADED_PHONE_GROUPS["progress"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["progress"] = False
        print("rivia: layer 5 editor did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def trust_routes():
    """The app's layer 6 card (GET /phone/v1/screens/trust, POST /phone/v1/settings/trust, feedback, skill, kill, and
    POST /phone/v1/turn/words, emotion spec Step 6.9): her two scores (making things up, following her rules), thumbs on
    her messages, your words and corrections, her skills, and the off switch. Plain routes behind the app token, never
    MCP tools, so Gemini can't see or call them. If they fail to load, the server keeps serving without them."""
    try:
        import rivia_trust_app
        out = [_logged_route(r, "app_trust", "route.trust") for r in rivia_trust_app.routes()]
        _LOADED_PHONE_GROUPS["trust"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["trust"] = False
        print("rivia: layer 6 card did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def reading_routes():
    """The app's layer 7 card (GET /phone/v1/screens/reading, POST /phone/v1/settings/reading,
    POST /phone/v1/settings/reading/pattern, emotion spec Step 7.11): how she reads you against your own normal, pattern
    guesses you confirm or reject, and the questions she would have asked (shadow). Plain routes behind the app token,
    never MCP tools, so Gemini can't see or call them. If they fail to load, the server keeps serving without them."""
    try:
        import rivia_reading_app
        out = [_logged_route(r, "app_reading", "route.reading") for r in rivia_reading_app.routes()]
        _LOADED_PHONE_GROUPS["reading"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["reading"] = False
        print("rivia: layer 7 card did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def style_routes():
    """The app's layer 8 card (GET /phone/v1/screens/style, POST /phone/v1/settings/style, emotion spec Step 8.11): how
    she would sound (shadow: her replies don't change yet), the steady-then-calmer plan when you're worked up, and the
    Layer 8 values. Plain routes behind the app token, never MCP tools, so Gemini can't see or call them. If they fail
    to load, the server keeps serving without them."""
    try:
        import rivia_style_app
        out = [_logged_route(r, "app_style", "route.style") for r in rivia_style_app.routes()]
        _LOADED_PHONE_GROUPS["style"] = True
        return out
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["style"] = False
        print("rivia: layer 8 card did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []


def connectors_routes():
    """The Connectors screen, pending confirmations and per-connector settings (GET /phone/v1/screens/connectors,
    GET /phone/v1/screens/connectors/pending, POST /phone/v1/settings/connectors, POST /phone/v1/settings/connectors/confirm).
    Plain routes behind the app token, never MCP tools, so Gemini can't see or call them. If they fail to load,
    the server keeps serving without them."""
    try:
        import rivia_connectors_app
        out = [_logged_route(r, "app_connectors", "route.connectors") for r in rivia_connectors_app.routes()]
        _LOADED_PHONE_GROUPS["connectors"] = True
    except Exception as e:  # noqa: BLE001
        _LOADED_PHONE_GROUPS["connectors"] = False
        print("rivia: connector routes did not load (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        out = []
    try:
        import rivia_agent_jobs_app
        out.extend(_logged_route(r, "app_agent_jobs", "route.agent_jobs") for r in rivia_agent_jobs_app.routes())
    except Exception as exc:
        print("rivia: agent job routes did not load (%s)." % type(exc).__name__, file=sys.stderr)
    return out


def _logged_route(route, tool="app_emotion", action="route.emotion"):
    """The emotion button's route, with each press timed in the call log (emotion spec Step 4.1, Jordan Nov 22:
    "They can be logged especially for response time and failures"): tool "app_emotion", door "app",
    action "route.emotion". Wrapped here in core, so rivia_emotion_app still imports no tool code (its Step 1
    guard). A 5xx logs "internal" (her failure); a 4xx logs "http_<status>" (a refused press: locked or bad
    input), which the body signals don't count as hers. The call log is not the tool table: nothing is added to
    rivia_tools.ACTIONS or tools/list. Logging never changes the reply."""
    import time
    from starlette.routing import Route
    from starlette.responses import JSONResponse
    import rivia_phone_paths as phone_paths
    import rivia_turn_app as turn_app
    inner = route.endpoint
    protected = turn_app.protects_request(route.path)
    if protected:
        allowed_methods = phone_paths.methods_for_paths()[route.path]
        if "GET" in allowed_methods:
            allowed_methods += ("HEAD",)

    async def endpoint(request):
        t0 = time.perf_counter()
        resp = None
        if protected:
            if request.method not in allowed_methods:
                # The handler supplies its existing 405 before the wrapper reads or logs the request.
                return await inner(request)
            try:
                request.state.is_private = await turn_app.request_is_private(request)
            except turn_app.InvalidRequestBody as exc:
                return exc.response
            if request.state.is_private:
                if request.method == "POST" and not turn_app.has_private_reply(route.path):
                    return JSONResponse(turn_app.PRIVATE_ANSWER)
                return await inner(request)
        try:
            resp = await inner(request)
            return resp
        finally:
            try:
                status = getattr(resp, "status_code", 500)
                ok = status < 400
                code = None if ok else ("internal" if status >= 500 else "http_%d" % status)
                tools.log_call("app", tool, action, ok, code,
                               int((time.perf_counter() - t0) * 1000))
            except Exception:  # noqa: BLE001
                pass

    wrapped = Route(route.path, endpoint, methods=sorted(route.methods or ()), name=route.name)
    wrapped._rivia_log_tool = tool
    wrapped._rivia_log_action = action
    return wrapped


class _AccessFormatter(logging.Formatter):
    def format(self, record):
        # Uvicorn passes (client address, method, request target, HTTP version, status).
        _, method, target, _, status = record.args
        path = target.partition("?")[0]
        # A webhook's secret is the end of its path: never log it, however the path is spelled.
        decoded = path
        for _ in range(3):
            decoded = unquote(decoded)
        if "hook" in decoded.lower():
            path = "/hook/v1/…"
        return "%s %s %d" % (method, path, status)


if __name__ == "__main__":
    from copy import deepcopy

    import uvicorn
    from uvicorn.config import LOGGING_CONFIG

    port = 8787
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    print("rivia server starting (doors /rivia/v1/mcp, /phone/v1/ and /hub/v1/mcp, http 127.0.0.1:%d). Ctrl+C to stop."
          % port, file=sys.stderr)
    log_config = deepcopy(LOGGING_CONFIG)
    log_config["formatters"]["access"] = {"()": _AccessFormatter}
    # ws="none": nothing here uses WebSockets, and a rejected handshake would log the full path (a webhook's secret).
    uvicorn.run(public_app(), host="127.0.0.1", port=port, proxy_headers=True, log_config=log_config, ws="none")
