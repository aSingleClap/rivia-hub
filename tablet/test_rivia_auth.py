"""Door auth (rivia_auth) after the core split: app and admin tokens, the bearer gate, and the
removed bot door. Stdlib only, throwaway secrets: python test_rivia_auth.py"""
import asyncio, json, os, secrets, subprocess, sys, tempfile, time

_DOT = tempfile.mkdtemp()
os.environ.update(RIVIA_DB=os.path.join(_DOT, "t.db"), RIVIA_DOTDIR=_DOT, RIVIA_DIR=os.path.join(_DOT, "rivia"),
                  RIVIA_JWT_KEY=secrets.token_hex(32), RIVIA_CORS_ORIGINS="https://hub.example")
for k in ("RIVIA_PASS_HASH", "RIVIA_TOTP_SECRET"):
    os.environ.pop(k, None)  # no longer needed: the consent page is gone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jwt
import rivia_auth as ra

HERE = os.path.dirname(os.path.abspath(__file__))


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

# 6b. Refactor piece 4, PR A: the door table (the new names; the old /app/ and /admin/ answer until PR B)
print("6b. the door table")
ok([(d.name, d.prefix, d.client, d.legacy) for d in ra.DOOR_TABLE] == [
    ("rivia", "/rivia/", ra.APP_CLIENT, False), ("phone", "/phone/", ra.APP_CLIENT, False),
    ("hub", "/hub/", ra.ADMIN_CLIENT, False), ("app (old)", "/app/", ra.APP_CLIENT, True),
    ("admin (old)", "/admin/", ra.ADMIN_CLIENT, True)], "one door table: rivia, phone, hub (and the two old names)")
ok(not hasattr(ra, "APP_PREFIX") and not hasattr(ra, "ADMIN_PREFIX") and not hasattr(ra, "APP_LOGIN_PATH"),
   "APP_PREFIX, ADMIN_PREFIX and APP_LOGIN_PATH are gone")
ok(ra.RESOURCE == ra.ISSUER + "/mcp", "RESOURCE is unchanged, so every issued token stays valid")
for client, path, want in ((ra.APP_CLIENT, "/rivia/v1/mcp", True), (ra.APP_CLIENT, "/phone/v1/trust", True),
                           (ra.APP_CLIENT, "/phone/v1/trust/words", True), (ra.APP_CLIENT, "/hub/v1/mcp", False),
                           (ra.ADMIN_CLIENT, "/hub/v1/mcp", True), (ra.ADMIN_CLIENT, "/rivia/v1/mcp", False),
                           (ra.ADMIN_CLIENT, "/phone/v1/trust", False), (ra.APP_CLIENT, "/rivia", True),
                           (ra.APP_CLIENT, "/riviax/v1/mcp", False), (ra.APP_CLIENT, "/phonex", False),
                           (ra.APP_CLIENT, "/app/mcp", True), (ra.ADMIN_CLIENT, "/admin/mcp", True),
                           (ra.APP_CLIENT, "/admin/mcp", False), (ra.ADMIN_CLIENT, "/app/mcp", False),
                           ("grok-test", "/rivia/v1/mcp", False)):
    ok(ra.token_fits_path(client, path) is want, "%s on %s -> %s" % (client, path, "opens" if want else "refused"))
ok(ra.is_open_path("/health", "GET") and ra.is_open_path("/phone/v1/login", "POST")
   and ra.is_open_path("/app/login", "POST") and not ra.is_open_path("/admin/login", "POST")
   and not ra.is_open_path("/app/loginx", "POST") and not ra.is_open_path("/phone/v1/login", "GET"),
   "open: /health and POST /phone/v1/login (the old POST /app/login too, until PR B)")
ok(ra.is_legacy_path("/app/mcp") and ra.is_legacy_path("/admin/mcp") and ra.is_legacy_path("/app/trust")
   and not ra.is_legacy_path("/rivia/v1/mcp") and not ra.is_legacy_path("/phone/v1/login")
   and not ra.is_legacy_path("/hub/v1/mcp") and not ra.is_legacy_path("/application"), "which paths are the old names")

print("6c. the new doors, the wrong token on each, and the old names")
LOG = ra.legacy_log_path()
ok(LOG == os.path.join(_DOT, "rivia", "logs", "old-doors.log"), "the old-door log is <RIVIA_DIR>/logs/old-doors.log")


def log_lines():
    try:
        return open(LOG).read().splitlines()
    except OSError:
        return []


appt = ra.mint_door_token("app")["token"]
admt = ra.mint_door_token("admin")["token"]
for path in ("/rivia/v1/mcp", "/hub/v1/mcp"):
    ok(call("POST", path, appt if "rivia" in path else admt).status == 200, "the right token opens %s" % path)
ok(call("POST", "/hub/v1/mcp", appt).status == 403 and call("POST", "/hub/v1/anything", appt).status == 403,
   "the app token is rejected on /hub/ (403)")
ok(call("POST", "/rivia/v1/mcp", admt).status == 403 and call("POST", "/phone/v1/trust", admt).status == 403
   and call("GET", "/phone/v1/emotion", admt).status == 403, "the admin token is rejected on /rivia/ and /phone/ (403)")
ok(call("GET", "/phone/v1/trust").status == 401, "no token on /phone/ -> 401")
ok(call("POST", "/phone/v1/mcp", appt).status == 404, "there is no MCP on /phone/ (404)")
ok(log_lines() == [], "calls on the new doors write nothing to the old-door log")
r = call("POST", "/app/mcp", appt)
ok(r.status == 200 and r.json()["client"] == ra.APP_CLIENT, "the old /app/mcp still opens with the app token")
ok(call("POST", "/admin/mcp", admt).status == 200, "the old /admin/mcp still opens with the admin token")
ok(call("POST", "/admin/mcp", appt).status == 403 and call("POST", "/app/mcp", admt).status == 403,
   "the old doors keep their wrong-token rule too (403)")
ok(call("POST", "/app/mcp").status == 401, "no token on /app/mcp -> 401")
lines = log_lines()
import re
shape = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d old-door [A-Z]+ /\S* (\d{3}|-)$")
ok(len(lines) == 5 and all(shape.match(l) for l in lines), "one line per old-path call, in a fixed shape: %r" % lines)
ok([l.split(" ", 2)[2] for l in lines] == ["POST /app/mcp 200", "POST /admin/mcp 200", "POST /admin/mcp 403",
                                           "POST /app/mcp 403", "POST /app/mcp 401"],
   "each line has the method, the path and the status the gate answered")
ok(appt not in "\n".join(lines) and admt not in "\n".join(lines), "the log never holds a token")
n = len(log_lines())
call("GET", "/app/trust?after=secret-m1", appt)
ok(len(log_lines()) == n + 1 and "secret" not in log_lines()[-1] and "?" not in log_lines()[-1], "no query string in the log")
for p in ("/rivia/v1/mcp", "/hub/v1/mcp", "/phone/v1/trust", "/health", "/mcp"):
    call("POST", p, appt)
ok(len(log_lines()) == n + 1, "the new doors, /health and the removed /mcp add no log lines")
ok(call("POST", "/app/login").status != 401 and log_lines()[-1].endswith(" /app/login " + str(call("POST", "/app/login").status)),
   "the old POST /app/login stays open (no bearer) and is logged too")
big = ra.LEGACY_LOG_MAX
ra.LEGACY_LOG_MAX = 10
ra.log_legacy_call("GET", "/app/x", 200)
ra.LEGACY_LOG_MAX = big
ok(os.path.exists(LOG + ".1") and len(log_lines()) == 1, "a log over its size cap moves aside to old-doors.log.1")
os.chmod(os.path.dirname(LOG), 0o500)
try:
    ra.log_legacy_call("GET", "/app/y", 200)   # a log that can't be written never raises
    ok(True, "an unwritable log never raises")
finally:
    os.chmod(os.path.dirname(LOG), 0o700)

# 7. revoke-all and the CLI
cli_env = dict(os.environ)
r = subprocess.run([sys.executable, os.path.join(HERE, "rivia_auth.py"), "revoke-all"],
                   capture_output=True, text=True, env=cli_env)
ok(r.returncode == 0 and "Revoked" in r.stdout, "revoke-all runs")
ok(call("POST", "/rivia/v1/mcp", app2["token"]).status == 401 and call("POST", "/hub/v1/mcp", adm["token"]).status == 401
   and not os.path.exists(adm["path"]), "revoke-all voids every token and clears the stored admin token")
r = subprocess.run([sys.executable, os.path.join(HERE, "rivia_auth.py"), "setup"], capture_output=True, text=True,
                   env=cli_env)
ok(r.returncode == 0 and "RIVIA_JWT_KEY=" in r.stdout and "TOTP" not in r.stdout and "PASS_HASH" not in r.stdout,
   "setup prints only the JWT key (no passphrase or TOTP any more)")
r = subprocess.run([sys.executable, os.path.join(HERE, "rivia_auth.py"), "mint-token", "admin"],
                   capture_output=True, text=True, env=cli_env)
ok(r.returncode == 0 and "eyJ" not in r.stdout + r.stderr, "the admin mint never prints the token")

print("\nAUTH PASS")
