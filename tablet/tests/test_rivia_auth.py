"""Door auth (rivia_auth) after the core split: app and admin tokens, the bearer gate, and the
removed bot door. Stdlib only, throwaway secrets: python test_rivia_auth.py"""
import asyncio, json, os, secrets, socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request

_DOT = tempfile.mkdtemp()
os.environ.update(RIVIA_DB=os.path.join(_DOT, "t.db"), RIVIA_DOTDIR=_DOT, RIVIA_DIR=os.path.join(_DOT, "rivia"),
                  RIVIA_JWT_KEY=secrets.token_hex(32), RIVIA_CORS_ORIGINS="https://hub.example",
                  RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=os.path.join(_DOT, "google_token.json"))
for k in ("RIVIA_PASS_HASH", "RIVIA_TOTP_SECRET"):
    os.environ.pop(k, None)  # no longer needed: the consent page is gone
import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
import jwt
import rivia_auth as ra


async def door(scope, receive, send):
    from starlette.responses import JSONResponse
    await JSONResponse({"ok": True, "path": scope["path"], "client": scope["state"]["claims"]["client_id"]})(
        scope, receive, send)


APP = ra.build_app(app_mcp=door, admin_mcp=door)


class R:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.text = status, headers, body.decode()

    def json(self):
        return json.loads(self.text)


def call(method, path, token=None, headers=None):
    path, _, query = path.partition("?")
    hdrs = [(b"host", b"mcp.rivia.observer"), (b"content-type", b"application/json"), (b"content-length", b"2")]
    if token:
        hdrs.append((b"authorization", ("Bearer " + token).encode()))
    for k, v in (headers or {}).items():
        hdrs.append((k.lower().encode(), v.encode()))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
             "scheme": "https", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
             "root_path": "", "headers": hdrs, "server": ("mcp.rivia.observer", 443), "client": ("1.2.3.4", 1)}
    sent, out = [False], {"status": 0, "headers": {}, "body": b""}

    async def receive():
        if sent[0]:
            return {"type": "http.disconnect"}
        sent[0] = True
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(m):
        if m["type"] == "http.response.start":
            out["status"] = m["status"]
            out["headers"] = {k.decode().lower(): v.decode() for k, v in m["headers"]}
        elif m["type"] == "http.response.body":
            out["body"] += m.get("body", b"")
    asyncio.run(APP(scope, receive, send))
    return R(out["status"], out["headers"], out["body"])


def ok(cond, label):
    assert cond, label
    print("  ok ·", label)


def forged(client_id="rivia-app", kind="access", exp_in=3600, key=None, listed=True):
    now = int(time.time())
    jti = secrets.token_urlsafe(16)
    claims = {"iss": ra.ISSUER, "aud": ra.RESOURCE, "sub": "owner", "client_id": client_id, "jti": jti,
              "iat": now, "exp": now + exp_in, "kind": kind, "scope": ra.SCOPE}
    if listed:
        with ra.db() as c:
            c.execute("insert into tokens values(?,?,?,?,0)", (jti, client_id, kind, now + exp_in))
    return jwt.encode(claims, key or os.environ["RIVIA_JWT_KEY"], algorithm="HS256")


# 1. no token: the doors are 401, anything else is 404 (the bot door and OAuth are gone)
for p in ("/rivia/v1/mcp", "/hub/v1/mcp"):
    r = call("POST", p)
    ok(r.status == 401 and r.headers.get("www-authenticate") == "Bearer", "POST %s without a token -> 401" % p)
for m, p in (("POST", "/mcp"), ("GET", "/"), ("GET", "/authorize"), ("POST", "/token"), ("POST", "/register"),
             ("GET", "/.well-known/oauth-protected-resource/mcp"), ("GET", "/.well-known/oauth-authorization-server")):
    ok(call(m, p).status == 404, "%s %s -> 404 (removed)" % (m, p))
ok(call("GET", "/health").status == 200 and call("GET", "/health").json() == {"ok": True}, "/health is open")

# 2. the app token: its own door only
app = ra.mint_door_token("app")
ok(app["client_id"] == ra.APP_CLIENT and app["days"] == ra.APP_TOKEN_DAYS and app["path"] is None,
   "mint app token: 365 days, not written to a file")
r = call("POST", "/rivia/v1/mcp", app["token"])
ok(r.status == 200 and r.json()["client"] == ra.APP_CLIENT, "the app token opens /rivia/v1/mcp")
r = call("POST", "/hub/v1/mcp", app["token"])
ok(r.status == 403 and r.json()["error"] == "wrong_door", "the app token on /hub/v1/mcp -> 403 wrong_door")
ok(call("POST", "/mcp", app["token"]).status == 404, "the app token finds no bot door (404)")
app2 = ra.mint_door_token("app")
ok(app2["revoked"] == 1 and call("POST", "/rivia/v1/mcp", app["token"]).status == 401,
   "a new app token revokes the old one (401)")
ok(call("POST", "/rivia/v1/mcp", app2["token"]).status == 200, "the new app token works")

# 3. the admin token: also has to match the file on the tablet
adm = ra.mint_door_token("admin")
ok(adm["path"] and os.stat(adm["path"]).st_mode & 0o777 == 0o600, "admin token saved mode 600")
ok(call("POST", "/hub/v1/mcp", adm["token"]).status == 200, "the admin token opens /hub/v1/mcp")
ok(call("POST", "/rivia/v1/mcp", adm["token"]).status == 403, "the admin token on /rivia/v1/mcp -> 403")
os.remove(adm["path"])
ok(call("POST", "/hub/v1/mcp", adm["token"]).status == 401, "an admin JWT without the stored file -> 401")
adm = ra.mint_door_token("admin")
ok(call("POST", "/rivia/v1/mcp", app2["token"]).status == 200, "minting an admin token leaves the app token alone")

# 4. bad tokens
ok(call("POST", "/rivia/v1/mcp", forged(exp_in=-60)).status == 401, "an expired token -> 401")
ok(call("POST", "/rivia/v1/mcp", forged(kind="refresh")).status == 401, "a refresh-kind token -> 401")
ok(call("POST", "/rivia/v1/mcp", forged(key=secrets.token_hex(32))).status == 401, "a token signed with another key -> 401")
ok(call("POST", "/rivia/v1/mcp", forged(listed=False)).status == 401, "a token not listed in auth.db -> 401")
bot = forged(client_id="grok-test")
ok(call("POST", "/rivia/v1/mcp", bot).status == 403 and call("POST", "/hub/v1/mcp", bot).status == 403,
   "an old bot token opens neither door (403)")
ok(ra.token_fits_path("grok-test", "/mcp") is False and ra.token_fits_path(ra.APP_CLIENT, "/rivia/v1/mcp"),
   "token_fits_path allows only the door's own prefix")

# 5. /phone/v1/login: POST only, no CORS (the sign-in itself is tested in test_app_login.py)
ok(ra.is_open_path("/phone/v1/login", "POST") and not ra.is_open_path("/phone/v1/login", "GET")
   and not ra.is_open_path("/phone/v1/loginx", "POST") and not ra.is_open_path("/phone/v1/login/x", "POST")
   and not ra.is_open_path("/rivia/v1/mcp", "POST") and not ra.is_open_path("/hub/v1/login", "POST"),
   "only a POST to exactly /phone/v1/login is open (plus /health)")

# 6. CORS for the hub's origin on the doors
pre = {"origin": "https://hub.example", "access-control-request-method": "POST",
       "access-control-request-headers": "authorization,content-type"}
r = call("OPTIONS", "/hub/v1/mcp", headers=pre)
ok(r.status == 200 and r.headers.get("access-control-allow-origin") == "https://hub.example",
   "the hub's preflight to /hub/v1/mcp is answered")
r = call("OPTIONS", "/hub/v1/mcp", headers=dict(pre, origin="https://evil.example"))
ok(r.headers.get("access-control-allow-origin") is None, "another origin gets no CORS headers")

# 6b. Refactor piece 4, PR B: the door table (only the three doors; the old /app/ and /admin/ doors are gone)
print("6b. the door table")
ok([(d.name, d.prefix, d.client) for d in ra.DOOR_TABLE] == [
    ("rivia", "/rivia/", ra.APP_CLIENT), ("phone", "/phone/", ra.APP_CLIENT),
    ("hub", "/hub/", ra.ADMIN_CLIENT)], "one door table: rivia, phone, hub only")
ok(not hasattr(ra, "APP_PREFIX") and not hasattr(ra, "ADMIN_PREFIX") and not hasattr(ra, "APP_LOGIN_PATH")
   and not hasattr(ra, "LEGACY_LOGIN_PATH") and not hasattr(ra, "LEGACY_MCP_MOUNTS")
   and not hasattr(ra, "is_legacy_path") and not hasattr(ra, "legacy_log_path") and not hasattr(ra, "log_legacy_call"),
   "old door constants, aliases and call log helpers are gone")
ok(ra.RESOURCE == ra.ISSUER + "/mcp", "RESOURCE is unchanged, so every issued token stays valid")
for client, path, want in ((ra.APP_CLIENT, "/rivia/v1/mcp", True), (ra.APP_CLIENT, "/phone/v1/screens/trust", True),
                           (ra.APP_CLIENT, "/phone/v1/turn/words", True), (ra.APP_CLIENT, "/hub/v1/mcp", False),
                           (ra.ADMIN_CLIENT, "/hub/v1/mcp", True), (ra.ADMIN_CLIENT, "/rivia/v1/mcp", False),
                           (ra.ADMIN_CLIENT, "/phone/v1/screens/trust", False), (ra.APP_CLIENT, "/rivia", True),
                           (ra.APP_CLIENT, "/riviax/v1/mcp", False), (ra.APP_CLIENT, "/phonex", False),
                           (ra.APP_CLIENT, "/app/mcp", False), (ra.ADMIN_CLIENT, "/admin/mcp", False),
                           (ra.APP_CLIENT, "/admin/mcp", False), (ra.ADMIN_CLIENT, "/app/mcp", False),
                           ("grok-test", "/rivia/v1/mcp", False)):
    ok(ra.token_fits_path(client, path) is want, "%s on %s -> %s" % (client, path, "opens" if want else "refused"))
ok(ra.is_open_path("/health", "GET") and ra.is_open_path("/phone/v1/login", "POST")
   and not ra.is_open_path("/app/login", "POST") and not ra.is_open_path("/admin/login", "POST")
   and not ra.is_open_path("/phone/v1/loginx", "POST") and not ra.is_open_path("/phone/v1/login", "GET"),
   "open: /health and POST /phone/v1/login only")

print("6c. the three doors and the wrong token on each")
appt = ra.mint_door_token("app")["token"]
admt = ra.mint_door_token("admin")["token"]
for path in ("/rivia/v1/mcp", "/hub/v1/mcp"):
    ok(call("POST", path, appt if "rivia" in path else admt).status == 200, "the right token opens %s" % path)
ok(call("POST", "/hub/v1/mcp", appt).status == 403 and call("POST", "/hub/v1/anything", appt).status == 403,
   "the app token is rejected on /hub/ (403)")
ok(call("POST", "/rivia/v1/mcp", admt).status == 403 and call("POST", "/phone/v1/settings/trust", admt).status == 403
   and call("GET", "/phone/v1/screens/emotion", admt).status == 403, "the admin token is rejected on /rivia/ and /phone/ (403)")
ok(call("GET", "/phone/v1/screens/trust").status == 401, "no token on /phone/ -> 401")
ok(call("POST", "/phone/v1/mcp", appt).status == 404, "there is no MCP on /phone/ (404)")

# 6d. Refactor piece 4, PR B: every old /app/ and /admin/ path returns 404 on a real test server,
# with an app token, with an admin token, or with no token, and nothing writes old-doors.log.
print("6d. old doors are gone (real test server -> 404, no old-doors.log)")
import uvicorn
import rivia_server as rs

with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    _PORT = _s.getsockname()[1]
_srv = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=_PORT, log_level="warning"))
threading.Thread(target=_srv.run, daemon=True).start()
for _ in range(200):
    if _srv.started:
        break
    time.sleep(0.05)
ok(_srv.started, "real test server started for old-doors 404 check")

phone_paths = sorted({r.path for r in rs.phone_routes()})
ok(len(phone_paths) >= 8 and all(p.startswith("/phone/v1/") for p in phone_paths),
   "derived old phone paths from live /phone/v1/ route list (%d routes)" % len(phone_paths))
old_phone_paths = ["/app/" + p[len("/phone/v1/"):] for p in phone_paths]


def _http_status(method, path, token=None):
    data = b"{}" if method == "POST" else None
    headers = {"content-type": "application/json"} if data is not None else {}
    if token:
        headers["authorization"] = "Bearer " + token
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (_PORT, path), data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


old_targets = ["/app/mcp", "/admin/mcp", "/app/login", "/app/", "/admin/", "/app", "/admin"] + old_phone_paths
failures = []
checked = 0
for path in old_targets:
    for method in ("GET", "POST"):
        for who, tok in (("none", None), ("app", appt), ("admin", admt)):
            st = _http_status(method, path, tok)
            checked += 1
            if st != 404:
                failures.append((method, path, who, st))
for path in ("/app/", "/admin/", "/app/mcp", "/admin/mcp"):
    for who, tok in (("none", None), ("app", appt), ("admin", admt)):
        st = _http_status("DELETE", path, tok)
        checked += 1
        if st != 404:
            failures.append(("DELETE", path, who, st))
ok(not failures, "all %d old-door requests (/app/mcp, /admin/mcp, /app/login, /app/, /admin/, %d old phone routes x GET/POST x none/app/admin) -> 404: %s"
   % (checked, len(old_phone_paths), failures[:5]))
# Real doors still keep their 401/403/200 behavior on the same live server
ok(_http_status("GET", "/health") == 200
   and _http_status("POST", "/rivia/v1/mcp") == 401 and _http_status("POST", "/rivia/v1/mcp", admt) == 403
   and _http_status("POST", "/hub/v1/mcp") == 401 and _http_status("POST", "/hub/v1/mcp", appt) == 403
   and _http_status("GET", "/phone/v1/screens/trust") == 401 and _http_status("GET", "/phone/v1/screens/trust", admt) == 403
   and _http_status("GET", "/phone/v1/screens/trust", appt) == 200,
   "real doors keep their 401/403/200 behavior alongside 404 for unknown/old paths")
old_log_file = os.path.join(os.environ["RIVIA_DIR"], "logs", "old-doors.log")
ok(not os.path.exists(old_log_file), "nothing writes logs/old-doors.log in RIVIA_DIR")
_srv.should_exit = True

# 7. revoke-all and the CLI
cli_env = dict(os.environ)
r = subprocess.run([sys.executable, _paths.src("rivia_auth.py"), "revoke-all"],
                   capture_output=True, text=True, env=cli_env)
ok(r.returncode == 0 and "Revoked" in r.stdout, "revoke-all runs")
ok(call("POST", "/rivia/v1/mcp", app2["token"]).status == 401 and call("POST", "/hub/v1/mcp", adm["token"]).status == 401
   and not os.path.exists(adm["path"]), "revoke-all voids every token and clears the stored admin token")
r = subprocess.run([sys.executable, _paths.src("rivia_auth.py"), "setup"], capture_output=True, text=True,
                   env=cli_env)
ok(r.returncode == 0 and "RIVIA_JWT_KEY=" in r.stdout and "TOTP" not in r.stdout and "PASS_HASH" not in r.stdout,
   "setup prints only the JWT key (no passphrase or TOTP any more)")
r = subprocess.run([sys.executable, _paths.src("rivia_auth.py"), "mint-token", "admin"],
                   capture_output=True, text=True, env=cli_env)
ok(r.returncode == 0 and "eyJ" not in r.stdout + r.stderr, "the admin mint never prints the token")

# 8. every sign-in database connection is closed again, by the code and not by chance (the gate opens one per request)
from unittest.mock import patch  # noqa: E402

opened, real_connect = [], ra.sqlite3.connect


def tracked(*a, **k):
    opened.append(real_connect(*a, **k))   # kept here, so nothing closes it by losing the last reference
    return opened[-1]


def still_open():
    out = 0
    for c in opened:
        try:
            c.execute("select 1")
            out += 1
        except ra.sqlite3.ProgrammingError:
            pass
    opened.clear()
    return out


with patch.object(ra.sqlite3, "connect", tracked):
    ra.init_db()
    ok(len(opened) == 1 and still_open() == 0, "setting up the database leaves nothing open")
    fresh = ra.mint_door_token("app", 1)["token"]
    ok(len(opened) == 2 and still_open() == 0, "a sign-in leaves nothing open")
    ok(ra.decode(fresh, "access")["client_id"] == ra.APP_CLIENT and len(opened) == 1 and still_open() == 0,
       "a checked token leaves nothing open")
    ok([call("POST", "/rivia/v1/mcp", t).status for t in (fresh, forged(listed=False), None)] == [200, 401, 401]
       and still_open() == 0, "the gate still lets in, refuses an unknown one and refuses none, with nothing left open")


class Broken:
    """A database that opens but can't be set up."""
    closed = False

    def execute(self, *a):
        raise ra.sqlite3.OperationalError("disk I/O error")

    def close(self):
        Broken.closed = True


with patch.object(ra.sqlite3, "connect", lambda *a, **k: Broken()):
    try:
        ra.db()
        raised = False
    except ra.sqlite3.OperationalError:
        raised = True
ok(raised and Broken.closed, "a database that can't be set up is closed, and the error still comes out")

print("\nAUTH PASS")
