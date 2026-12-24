"""T171: a Google sign-in must never quietly lose permissions.
A saved token with Gmail and calendar-change permission, then a sign-in that returns only the base set: the saved
token stays, the app is told what is missing, the 05:30 check says so once per loss, and no secret is printed.
Fake Google and a throwaway RIVIA_DIR / HOME; never touches ~/rivia or ~/.rivia and never calls Google.
    python test_google_permissions.py
"""
import asyncio, base64, contextlib, glob, hashlib, io, json, os, secrets, stat, sys, tempfile, threading, time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer as HTTPServer
from urllib.parse import parse_qs

_salt = secrets.token_bytes(16)
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
BIN = os.path.join(TMP, "bin")
NOTIFY = os.path.join(TMP, "notify.log")
os.makedirs(DOT, mode=0o700)
os.makedirs(BIN)
CID, CSEC = "client-" + secrets.token_hex(4) + ".apps.googleusercontent.com", "csecret-" + secrets.token_hex(8)
SUB = "sub-" + secrets.token_hex(6)
EMAIL = "owner-" + secrets.token_hex(3) + "@example.com"
TOKEN_FILE = os.path.join(DOT, "google_token.json")
os.environ.update(
    HOME=TMP, RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=DOT, RIVIA_GOOGLE_TOKEN_PATH=TOKEN_FILE,
    RIVIA_DB=os.path.join(TMP, "auth.db"), RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_PASS_HASH=_salt.hex() + "$" + hashlib.scrypt(b"x" * 16, salt=_salt, n=2**14, r=8, p=1).hex(),
    RIVIA_TOTP_SECRET=base64.b32encode(secrets.token_bytes(20)).decode().rstrip("="),
    RIVIA_GOOGLE_CLIENT_ID=CID, RIVIA_GOOGLE_CLIENT_SECRET=CSEC, RIVIA_LOGIN_EMAIL=EMAIL,
    RIVIA_SIGNIN_CHECK="0", RIVIA_NOTIFY_LOG=NOTIFY, RIVIA_CONNECTORS="1",
)
for k in ("RIVIA_GOOGLE_WEB_CLIENT_ID", "RIVIA_GOOGLE_WEB_CLIENT_SECRET", "RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(k, None)
import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

fake_bin = os.path.join(BIN, "termux-notification")
with open(fake_bin, "w") as f:
    f.write("#!/usr/bin/env python3\nimport json, os, sys\n"
            "open(os.environ['RIVIA_NOTIFY_LOG'], 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n")
os.chmod(fake_bin, os.stat(fake_bin).st_mode | stat.S_IEXEC)
os.environ["PATH"] = BIN + os.pathsep + os.environ.get("PATH", "")

import jwt
import rivia_applogin as al
import rivia_gcal as gcal
import rivia_google as google
import rivia_toggles as toggles
import rivia_routines as routines

TALK_OK = [0]
_real_talk_fn = gcal._announce_talk


def _counted_talk(*a, **k):
    r = _real_talk_fn(*a, **k)
    TALK_OK[0] += bool(r)
    return r


gcal._announce_talk = _counted_talk

GMAIL = "https://www.googleapis.com/auth/gmail.readonly"
CALW = "https://www.googleapis.com/auth/calendar.events.owned"
BASE = gcal.SCOPE_ALL
ID = "openid https://www.googleapis.com/auth/userinfo.email "


def ok(cond, label):
    assert cond, label
    print("  ok ·", label)


# ── fake Google: the code's first word picks the scopes; refresh obeys MODE ──
SECRETS_SEEN = []
ROTATED = [None]
INFLIGHT = threading.Event()
MODE = {"refresh": "ok", "delay": 0, "rotate": False, "scope": None, "idsub": None}
SEEN = []


def id_token(sub=None):
    tok = jwt.encode({"iss": "https://accounts.google.com", "aud": CID, "sub": sub or SUB, "email": EMAIL,
                      "email_verified": True, "iat": int(time.time()), "exp": int(time.time()) + 3600},
                     "not-google", algorithm="HS256")
    SECRETS_SEEN.append(tok)
    return tok


SCOPES_BY_KIND = {"base": BASE, "full": BASE + " " + GMAIL + " " + CALW, "gmailonly": BASE + " " + GMAIL,
                  "calonly": BASE + " " + CALW, "swap": BASE + " " + CALW}


class Google(BaseHTTPRequestHandler):
    def do_POST(self):
        form = {k: v[-1] for k, v in parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode(),
                                                keep_blank_values=True).items()}
        SEEN.append(form)
        if form.get("grant_type") == "refresh_token":
            INFLIGHT.set()
            if MODE["refresh"] == "invalid_client":
                status, obj = 401, {"error": "invalid_client"}
            elif MODE["refresh"] == "ok":
                access = "ya29.refreshed-" + secrets.token_hex(6)
                SECRETS_SEEN.append(access)
                status, obj = 200, {"access_token": access, "expires_in": 3599, "token_type": "Bearer"}
                time.sleep(MODE["delay"])
                if MODE["rotate"]:
                    obj["refresh_token"] = ROTATED[0] = "1//rotated-" + secrets.token_hex(6)
                    SECRETS_SEEN.append(obj["refresh_token"])
                if MODE["scope"]:
                    obj["scope"] = MODE["scope"]
                if MODE["idsub"]:
                    obj["id_token"] = id_token(MODE["idsub"])
            elif MODE["refresh"] == "weird":
                status, obj = 400, {"error": "Bad<script>", "error_description": "secret detail for " + EMAIL}
            elif MODE["refresh"] == "invalid_grant":
                status, obj = 400, {"error": "invalid_grant"}
            elif MODE["refresh"] == "server":
                status, obj = 400, {"error": "temporarily_unavailable"}
            else:  # "drop": hang up
                self.connection.close()
                return
        else:
            kind = form.get("code", "").split("-")[0]
            access, refresh = "ya29.new-" + secrets.token_hex(6), "1//new-refresh-" + secrets.token_hex(6)
            SECRETS_SEEN.extend([access, refresh])
            status, obj = 200, {"access_token": access, "refresh_token": refresh, "expires_in": 3599,
                                "token_type": "Bearer", "scope": ID + SCOPES_BY_KIND[kind], "id_token": id_token()}
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        body = json.dumps({"items": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


httpd = HTTPServer(("127.0.0.1", 0), Google)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
os.environ["RIVIA_GOOGLE_TOKEN_URL"] = "http://127.0.0.1:%d/token" % httpd.server_address[1]
os.environ["RIVIA_GOOGLE_EVENTS_URL"] = "http://127.0.0.1:%d/events" % httpd.server_address[1]

OUT = io.StringIO()   # everything the code prints, to prove no secret is in it


def mint(kind):
    tok = "app-" + secrets.token_hex(8)
    SECRETS_SEEN.append(tok)
    return {"token": tok, "days": 365}


def switch(name, on):
    os.makedirs(os.path.dirname(toggles.path()), exist_ok=True)
    with open(toggles.path(), "w") as f:
        cur = getattr(switch, "cur", {})
        cur["connector." + name] = on
        switch.cur = cur
        json.dump({"version": toggles.VERSION, "choices": cur}, f)


def save(scope, refresh="1//saved-refresh-", account=SUB, client=None):
    r = refresh + secrets.token_hex(4)
    SECRETS_SEEN.append(r)
    t = {"refresh_token": r, "access_token": "", "expiry": 0, "scope": scope, "token_type": "Bearer"}
    if account:
        t["account"] = account
    if client:
        t["client"] = client
    google.save_tokens(t)
    return r


def saved():
    return json.load(open(TOKEN_FILE))


def signin(kind):
    code = "%s-%s" % (kind, secrets.token_urlsafe(16))
    SECRETS_SEEN.append(code)          # the very code that is submitted
    with contextlib.redirect_stderr(OUT):
        reply = al.login(code, mint)
    al.after_reply(reply)              # the handler runs this after the phone has its answer
    return reply


def notices():
    return [json.loads(x) for x in open(NOTIFY)] if os.path.exists(NOTIFY) else []


def clear_notices():
    if os.path.exists(NOTIFY):
        os.remove(NOTIFY)


# ── needed = base + switched-on connectors ──
n = google.needed_permissions()
ok(n["needed"] == list(google.REQUIRED_SCOPES) and n["checked"] is True, "nothing switched on: needed is the base set")
ok(gcal.login_scope() == gcal.SCOPE_ALL, "google-login asks for the base set when no connector is on")
switch("gmail", True)
n = google.needed_permissions()
ok(GMAIL in n["needed"] and CALW not in n["needed"], "Gmail switched on adds its permission")
ok(GMAIL in gcal.login_scope().split() and set(gcal.login_scope().split()) == set(n["needed"]),
   "google-login asks for exactly what is needed")
ok(GMAIL in google.allowed_scopes(), "a separate process accepts a switched-on connector's scope")
switch("calendar", True)
n = google.needed_permissions()
ok({GMAIL, CALW} <= set(n["needed"]) and [g["connector"] for g in n["groups"]] == ["rivia", "calendar", "gmail"],
   "Calendar switched on later adds calendar-change permission, grouped by connector")
switch("calendar", False)
ok(CALW not in google.needed_permissions()["needed"], "switched off again: no longer needed")
switch("calendar", True)

# ── the failure that happened: saved token has Gmail and calendar changes; the sign-in returns the base set ──
old_refresh = save(BASE + " " + GMAIL + " " + CALW)
MODE["refresh"] = "ok"
before = open(TOKEN_FILE, "rb").read()
n_backups = len(glob.glob(TOKEN_FILE + ".bak-*"))
r = signin("base")
ok(r["ok"] is True and r["kept"] is True and r["checked"] is True, "narrower sign-in, saved token alive: ok, kept, checked")
ok(r["missing_scopes"] == [] and r["missing_permissions"] == [], "nothing is missing because the saved token was kept")
ok(saved()["refresh_token"] == old_refresh and GMAIL in saved()["scope"] and saved()["account"] == SUB,
   "the saved token (refresh token, permissions, account) is kept; only its access token is renewed")
ok(len(glob.glob(TOKEN_FILE + ".bak-*")) == n_backups, "nothing was replaced, so no backup was needed")
ok(google.REQUIRED_SCOPES[1] in saved()["scope"], "the backup's permission (drive.file) is still there")
REPLY_KEYS = {"ok", "app_token", "expires_in", "kept", "checked", "missing_permissions", "missing_scopes",
              "needed_scopes", "connectors_checked"}
ok(set(r) == REPLY_KEYS and r["expires_in"] == 365 * 86400, "the reply has exactly the old fields plus the new ones, nothing else")

# ── equal and broader sign-ins replace it ──
r = signin("full")
ok(r["kept"] is False and r["missing_scopes"] == [] and saved()["refresh_token"].startswith("1//new-refresh"),
   "an equal sign-in is saved")
ok(len(glob.glob(TOKEN_FILE + ".bak-*")) == n_backups + 1, "and the old file was backed up first")
save(BASE)
r = signin("full")
ok(r["kept"] is False and GMAIL in saved()["scope"] and r["missing_scopes"] == [], "a broader sign-in is saved")

# ── saved token dead / can't be tried ──
save(BASE + " " + GMAIL + " " + CALW)
MODE["refresh"] = "invalid_grant"
r = signin("base")
ok(r["kept"] is False and GMAIL not in saved()["scope"], "saved token refused by Google (invalid_grant): the new one is saved")
ok(set(r["missing_scopes"]) == {GMAIL, CALW}, "and what is missing is listed with the full scope strings")
ok([g["connector"] for g in r["missing_permissions"]] == ["calendar", "gmail"], "missing is named by connector")
save(BASE + " " + GMAIL + " " + CALW)
MODE["refresh"] = "drop"
r = signin("base")
ok(r["kept"] is True and r["checked"] is False and GMAIL in saved()["scope"],
   "refresh could not be tried (network): the saved token stays, checked is false")
MODE["refresh"] = "server"
r = signin("base")
ok(r["kept"] is True and r["checked"] is False, "a Google error that is not invalid_grant does not count as dead")
MODE["refresh"] = "ok"

# ── some gained, some lost ──
save(BASE + " " + GMAIL)
r = signin("calonly")
ok(r["kept"] is True, "new has calendar but lost Gmail, equal count: tie keeps the saved one")
save(BASE + " " + GMAIL)
switch("calendar", True)
r = signin("full")
ok(r["kept"] is False, "a superset replaces")
save(BASE)
r = signin("gmailonly")
ok(r["kept"] is False and r["missing_scopes"] == [CALW], "covers more: saved, and the one still missing is listed")
# a saved token with 1 of 2 and a new one with the other 1: tie, keep saved
save(BASE + " " + GMAIL)
r = signin("swap")
ok(r["kept"] is True and set(r["missing_scopes"]) == {CALW}, "tie keeps the saved token and lists what is still missing")

# ── base permission: never lost ──
save(BASE + " " + GMAIL)
with contextlib.redirect_stderr(OUT):
    try:
        # a sign-in without drive.file is still refused outright, as before
        SCOPES_BY_KIND["nodrive"] = google.SCOPE_READ
        al.login("nodrive-%s" % secrets.token_urlsafe(8), mint)
        refused = None
    except al.Refused as e:
        refused = e.reason
ok(refused == "missing_scopes" and GMAIL in saved()["scope"] and google.SCOPE_DRIVE_FILE in saved()["scope"],
   "a sign-in without the backup's permission is refused and the saved token is untouched")

# ── no connector list: base set only, and the sign-in still works ──
orig = google._connector_manifests
google._connector_manifests = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
n = google.needed_permissions()
ok(n["checked"] is False and n["needed"] == list(google.REQUIRED_SCOPES), "connectors unreadable: needed is the base set")
save(BASE)
r = signin("base")
ok(r["ok"] is True and r["connectors_checked"] is False and r.get("note") == "couldn't check connectors",
   "the sign-in still succeeds and says it couldn't check connectors")
google._connector_manifests = orig

# ── old token files (no client key, odd shapes) ──
with open(TOKEN_FILE, "w") as f:
    json.dump({"refresh_token": "1//old", "scope": BASE}, f)
r = signin("full")
ok(r["ok"] is True and r["kept"] is False, "an old-format token file is replaced normally")
with open(TOKEN_FILE, "w") as f:
    f.write("{not json")
r = signin("full")
ok(r["ok"] is True and r["kept"] is False and saved()["scope"], "a broken token file is replaced normally")
if os.path.exists(TOKEN_FILE):
    os.remove(TOKEN_FILE)
r = signin("base")
ok(r["ok"] is True and r["kept"] is False and set(r["missing_scopes"]) == {GMAIL, CALW},
   "first sign-in with no saved token: saved, missing listed")

# ═══ Round 2 ═══
FULL = BASE + " " + GMAIL + " " + CALW
MODE.update(refresh="ok", delay=0, rotate=False, scope=None, idsub=None)

# a. another Google account's saved token is never kept
save(FULL, account="other-" + secrets.token_hex(4))
r = signin("base")
ok(r["kept"] is False and saved()["account"] == SUB and GMAIL not in saved()["scope"],
   "a saved token of another Google account is replaced, not kept")
# a. no stored account and no proof: the new token is saved
save(FULL, account=None)
r = signin("base")
ok(r["kept"] is False and saved()["account"] == SUB, "no proof it is the same account: the new token is saved")
# a. the test refresh's id_token proves it: kept, and the account id is learned
save(FULL, account=None)
MODE["idsub"] = SUB
r = signin("base")
ok(r["kept"] is True and r["checked"] is True and saved()["account"] == SUB and GMAIL in saved()["scope"],
   "the refresh's id_token proves the account: kept, and the account id is stored")
MODE["idsub"] = "someone-" + secrets.token_hex(3)
save(FULL, account=None)
r = signin("base")
ok(r["kept"] is False, "the refresh's id_token names another account: the new token is saved")
MODE["idsub"] = None
# a. saved by the phone path (client web) counts as proven
os.environ.update(RIVIA_GOOGLE_WEB_CLIENT_ID=CID, RIVIA_GOOGLE_WEB_CLIENT_SECRET=CSEC)
save(FULL, account=None, client="web")
r = signin("base")
ok(r["kept"] is True and saved().get("client") == "web", "a token saved by the phone path is proven")
# d. a missing client setup counts as 'can't be used', not unknown
save(FULL, account=SUB, client="web")
os.environ.pop("RIVIA_GOOGLE_WEB_CLIENT_ID")
os.environ.pop("RIVIA_GOOGLE_WEB_CLIENT_SECRET")
r = signin("base")
ok(r["kept"] is False and r["checked"] is True, "saved web token whose client setup is gone: dead, the new one is saved")

# b. a legacy token without drive.file is never kept over one that has it
save(GMAIL + " " + google.SCOPE_READ)
r = signin("base")
ok(r["kept"] is False and google.SCOPE_DRIVE_FILE in saved()["scope"], "a legacy token without drive.file is not kept")
save(BASE + " " + GMAIL + " " + CALW)
r = signin("base")
ok(r["kept"] is True and google.SCOPE_DRIVE_FILE in saved()["scope"], "(a kept token always holds every base permission)")

# d. rotation: the new refresh token is saved with the kept token; Google's scopes decide
save(FULL)
MODE["rotate"] = True
r = signin("base")
ok(r["kept"] is True and saved()["refresh_token"] == ROTATED[0], "Google rotated the refresh token: the new one is saved with the kept token")
MODE["rotate"] = False
save(FULL)
MODE["scope"] = BASE   # Google says the saved token now holds only the base set
r = signin("base")
ok(r["kept"] is False and saved()["refresh_token"].startswith("1//new-refresh"),
   "Google's own scopes decide: the saved token no longer grants more, so the new one is saved")
MODE["scope"] = None
# d. five seconds in total by the clock
save(FULL)
MODE["delay"] = 8
t0 = time.time()
r = signin("base")
took = time.time() - t0
ok(5 <= took < 7.5 and r["kept"] is True and r["checked"] is False, "a slow refresh gives up after 5 s in total: kept, checked false (%.1f s)" % took)
MODE["delay"] = 0
time.sleep(3.2)

# c. two sign-ins at once, a refresh that finishes after a sign-in
for i in range(4):
    save(BASE)
    results = []
    barrier = threading.Barrier(2)
    met = []
    real_saved = al._saved_tokens

    def meeting():
        if not met or len(met) < 2:
            met.append(1)
            try:
                barrier.wait(timeout=5)       # both sign-ins have read the disk before either saves
            except threading.BrokenBarrierError:
                met.append("broken")
        return real_saved()

    al._saved_tokens = meeting
    ths = [threading.Thread(target=lambda k=k: results.append(signin(k))) for k in ("base", "full")]
    [t.start() for t in ths]
    [t.join() for t in ths]
    al._saved_tokens = real_saved
    ok(met[:2] == [1, 1] and "broken" not in met, "(both sign-ins really overlapped)")
    ok(GMAIL in saved()["scope"] and CALW in saved()["scope"] and len(results) == 2,
       "two sign-ins at once (%d): the broader token is on disk, whichever finished last" % i)
ok(not glob.glob(TOKEN_FILE + ".tmp*"), "no temporary files are left behind")
ok(stat.S_IMODE(os.stat(TOKEN_FILE).st_mode) == 0o600, "the token file keeps mode 600")
old = save(BASE)
started = google.load_tokens()
MODE["delay"] = 1.5
INFLIGHT.clear()
res = {}
th = threading.Thread(target=lambda: res.update(t=gcal.refresh_access(started)))
th.start()
ok(INFLIGHT.wait(5), "(the refresh is in flight)")
signin("full")
ok(th.is_alive(), "(the sign-in finished while the refresh was still running)")
th.join()
MODE["delay"] = 0
ok(saved()["refresh_token"].startswith("1//new-refresh") and saved()["refresh_token"] != old and GMAIL in saved()["scope"],
   "a refresh that finishes after a sign-in does not put the old token back")
ok(res["t"]["refresh_token"] == saved()["refresh_token"], "and it hands back the token that is on disk")
# same refresh-token string, different record: still not overwritten
old = save(BASE)
started = google.load_tokens()
MODE["delay"] = 1.0
INFLIGHT.clear()
th = threading.Thread(target=lambda: res.update(t=gcal.refresh_access(started)))
th.start()
ok(INFLIGHT.wait(5), "(the refresh is in flight)")
winner = dict(started, scope=FULL, access_token="winner-access", expiry=int(time.time()) + 3000)
google.save_tokens(winner)
th.join()
MODE["delay"] = 0
ok(saved()["scope"] == FULL and saved()["refresh_token"] == old and saved()["access_token"] == "winner-access",
   "a record that only differs in its other fields (same refresh token) is not overwritten either")
# a missing or unreadable file is never recreated
save(BASE)
started = google.load_tokens()
os.remove(TOKEN_FILE)
gcal.refresh_access(started)
ok(not os.path.exists(TOKEN_FILE), "a refresh never recreates a missing token file")
with open(TOKEN_FILE, "w") as f:
    f.write("{garbled")
gcal.refresh_access(started)
ok(open(TOKEN_FILE).read() == "{garbled", "and never overwrites one it can't read")
# lost the race against an expired winner: retries once from the winner's token
save(BASE)
started = google.load_tokens()
real_save = google.save_locked
calls = []


def racing_save(tokens, *, expect=None):
    if not calls:
        calls.append(1)
        google.save_tokens(dict(started, access_token="", expiry=0, scope=FULL))   # a winner that is already expired
    return real_save(tokens, expect=expect)


google.save_locked = racing_save
gcal.save_locked = racing_save
got = gcal.refresh_access(started)
google.save_locked = gcal.save_locked = real_save
ok(len(calls) == 1 and got["scope"] == FULL and saved()["scope"] == FULL and saved()["access_token"].startswith("ya29.refreshed"),
   "after losing the race it retries once from the winner's token")

# invalid_client counts as can't-be-used
save(FULL)
MODE["refresh"] = "invalid_client"
r = signin("base")
ok(r["kept"] is False and r["checked"] is True, "invalid_client: the saved token can't be used, the new one is saved")
MODE["refresh"] = "ok"

# 1. the phone gets its answer first: a hung notifier never delays it, and the old app token goes last
save(FULL)
gcal._set_marker(set())
hang = threading.Event()
real_notify0 = gcal.post_termux_notification
gcal.post_termux_notification = lambda content, title="Rivia": (hang.wait(8), {"ok": True})[1]
save(BASE)
checker = threading.Thread(target=lambda: gcal.maybe_announce_missing_permissions(
    google.missing_permissions_for(set(google.granted_scopes()))[1:]))
checker.start()
time.sleep(0.5)    # the check now holds the notice lock inside the hung notification
order = []
real_mint = mint


def tracking_mint(kind):
    order.append("mint")
    return real_mint(kind)


class FakeReq:
    async def body(self):
        c = "base-" + secrets.token_urlsafe(16)
        SECRETS_SEEN.append(c)
        return json.dumps({"server_auth_code": c}).encode()


al.reset_rate_limit()
t0 = time.time()
with contextlib.redirect_stderr(OUT):
    resp = asyncio.run(al.handle(FakeReq(), tracking_mint))
took = time.time() - t0
ok(resp.status_code == 200 and took < 3 and order == ["mint"], "the reply comes back at once while a notification hangs (%.1f s)" % took)
ok(resp.background is not None and checker.is_alive(), "the notice work is left for after the reply")
hang.set()
checker.join(15)
gcal.post_termux_notification = real_notify0
body0 = json.loads(resp.body)
ok(set(body0) == REPLY_KEYS, "(and the reply has the exact keys)")

# 4. couldn't check: sign-in leaves the marker as it is
gcal._set_marker({GMAIL})
orig_manifests = google._connector_manifests
google._connector_manifests = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
signin("base")
google._connector_manifests = orig_manifests
ok(gcal._marker() == {GMAIL}, "couldn't check connectors: a sign-in leaves the marker alone")
r = signin("base")
ok(gcal._marker() <= set(r["missing_scopes"]), "checked again: the marker follows the token")

# h. provider error text is reduced to its code
save(BASE)
MODE["refresh"] = "weird"
raised = False
try:
    gcal.refresh_access(google.load_tokens())
    msg = ""
except gcal.GcalError as e:
    msg, raised = str(e), True
MODE["refresh"] = "ok"
ok(raised and "secret detail" not in msg and EMAIL not in msg and "script" not in msg, "provider error text never reaches a message: %r" % msg)

# h. labels and scopes in replies must match the strict patterns
import tempfile as _tf
CDIR = _tf.mkdtemp(dir=TMP)


def connector(name, label, scopes, raw=None):
    d = os.path.join(CDIR, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "manifest.json"), "w") as f:
        f.write(raw if raw is not None else json.dumps({"name": name, "label": label, "google_scopes": scopes}))


os.environ["RIVIA_CONNECTORS_DIR"] = CDIR
for k in ("gmail", "calendar"):
    switch(k, False)
SHARED = "https://www.googleapis.com/auth/shared.thing"
connector("aaone", "One", [SHARED])
connector("bbtwo", "Two <b>", [SHARED])                       # a bad label falls back to the name
connector("ccdrive", "Drive", ["https://www.googleapis.com/auth/drive"])      # the server rejects Drive: skipped
connector("ddodd", "Odd", ["https://www.googleapis.com/auth/x y"])            # not a scope: skipped
for k in ("aaone", "bbtwo"):
    switch(k, True)
n = google.needed_permissions()
ok(n["checked"] is True and [g["connector"] for g in n["groups"]] == ["rivia", "aaone", "bbtwo"]
   and n["needed"].count(SHARED) == 1, "a scope shared by two connectors is listed under both, once in needed")
ok([g["label"] for g in n["groups"]] == [google.BASE_LABEL, "One", "bbtwo"], "a label that is not plain text falls back to the connector name")
ok(all(google.SCOPE_RE.match(x) for x in n["needed"]) and "drive" not in " ".join(n["needed"][2:]),
   "no Drive or odd scope from a connector (the server's validator)")
ok(SHARED in gcal.login_scope() and "auth/drive " not in gcal.login_scope() + " ", "desktop login asks for the same connector scopes")
switch("ccdrive", True)
ok(google.needed_permissions()["checked"] is False, "a switched-on connector the server would refuse to load: couldn't check")
switch("ccdrive", False)
# f. an unreadable manifest of a switched-on connector: couldn't check, never complete
connector("eebroken", None, None, raw="{broken")
switch("eebroken", True)
n = google.needed_permissions()
ok(n["checked"] is False and n["needed"] == list(google.REQUIRED_SCOPES), "a switched-on connector's manifest can't be read: couldn't check")
save(BASE + " " + SHARED)
pl = google.scopes_payload()
ok(pl["scopes_complete"] is False and pl["needs_relogin"] is False and pl["connectors_checked"] is False,
   "and the sign-in is never reported complete (but not called lost either)")
switch("eebroken", False)
ok(google.needed_permissions()["checked"] is True, "a broken manifest of a connector that is off doesn't matter")
with open(toggles.path(), "w") as f:
    f.write("{nope")
ok(google.needed_permissions()["checked"] is False, "unreadable switches: couldn't check")
for k in ("aaone", "bbtwo", "ccdrive", "ddodd", "eebroken"):
    switch.cur.pop("connector." + k, None)
switch("gmail", True)
switch("calendar", True)
os.environ.pop("RIVIA_CONNECTORS_DIR")

# ── the 05:30 check ──
NOW = datetime(2026, 12, 22, 6, 0, tzinfo=gcal.TZ)


def check(day=0):
    from datetime import timedelta
    return gcal.run_signin_check(now=NOW + timedelta(days=day), mark_ran=False)


save(BASE)
clear_notices()
c = check()
ok(c["ok"] is True and c["scopes_complete"] is False and c["needs_relogin"] is True, "check: not complete while connectors lack permissions")
ok(set(c["missing_scopes"]) == {GMAIL, CALW} and [g["connector"] for g in c["missing_permissions"]] == ["calendar", "gmail"],
   "check: missing_permissions by connector")
ok(c["permission_notice"] is True and len(notices()) == 1, "check: one notification for the loss")
text = notices()[0][3]
ok("Gmail" in text and "Calendar" in text and "Connectors, then Calendar" in text, "the notice is plain: %r" % text)
ok(c["status"]["scopes_complete"] is False, "status carries it too")
c = check(1)
ok(c["permission_notice"] is False and len(notices()) == 1, "the next night says nothing new")
switch("maps", True)   # maps manifest may declare no google scopes; the set must not change
c = check(2)
ok(len(notices()) == 1, "an unchanged missing set is not announced again")
# set grows: grant Gmail only, so only calendar missing: shrinks, no new notice
save(BASE + " " + GMAIL)
c = check(3)
ok(set(c["missing_scopes"]) == {CALW} and c["permission_notice"] is False and len(notices()) == 1,
   "the missing set shrinks: no new notice")
# restored then lost again: announced again
save(BASE + " " + GMAIL + " " + CALW)
c = check(4)
ok(c["scopes_complete"] is True and c["needs_relogin"] is False and c["missing_scopes"] == [], "check: complete once everything is granted")
save(BASE)
c = check(5)
ok(c["permission_notice"] is True and len(notices()) == 2, "lost again after a full restore: announced again")
# a set that grows: announce only when new scopes join
switch("gmail", False)
save(BASE)
c = check(6)
ok(set(c["missing_scopes"]) == {CALW}, "Gmail switched off: only calendar changes are missing")
c = check(7)
ok(len(notices()) == 2, "(already announced, no repeat)")
switch("gmail", True)
c = check(8)
ok(set(c["missing_scopes"]) == {GMAIL, CALW} and c["permission_notice"] is True and len(notices()) == 3,
   "a connector switched on later grows the set: announced again")
# the sign-in restoring everything re-arms the notice
save(BASE + " " + GMAIL)
MODE["refresh"] = "ok"
r = signin("full")
ok(r["missing_scopes"] == [], "sign-in restores everything")
save(BASE)
c = check(9)
ok(c["permission_notice"] is True, "restored through a sign-in then lost again: announced again")

# ── connectors that can't be listed: base only, check still reports and notes it ──
google._connector_manifests = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
c = check(10)
ok(c["connectors_checked"] is False and c.get("note") == "couldn't check connectors" and c["ok"] is True,
   "the check reports 'couldn't check connectors' and does not fail")
google._connector_manifests = orig

# ═══ Round 2: notices ═══
switch("gmail", True)
switch("calendar", True)
gcal._set_marker(set())
save(BASE)
real_notify, real_talk = gcal.post_termux_notification, gcal._announce_talk
# g. nothing delivered: the marker is not written, so the next check tries again
gcal.post_termux_notification = lambda content, title="Rivia": {"ok": False, "reason": "exit"}
gcal._announce_talk = lambda *a, **k: False
c = check(20)
ok(c["permission_notice"] is False and gcal._marker() == set(), "both deliveries failed: not marked as announced")
gcal.post_termux_notification, gcal._announce_talk = real_notify, real_talk
clear_notices()
c = check(21)
ok(c["permission_notice"] is True and len(notices()) == 1 and gcal._marker() == {GMAIL, CALW}, "the next check announces and marks it")
# g. the talk item alone going out is enough
gcal._set_marker(set())
gcal.post_termux_notification = lambda content, title="Rivia": {"ok": False, "reason": "missing"}
c = check(22)
ok(c["permission_notice"] is True and gcal._marker() == {GMAIL, CALW}, "only the talk item went out: that counts")
gcal.post_termux_notification = real_notify
# g. two checks at once announce once
gcal._set_marker(set())
clear_notices()
ths = [threading.Thread(target=lambda: check(23)) for _ in range(2)]
[t.start() for t in ths]
[t.join() for t in ths]
ok(len(notices()) == 1, "two checks at once announce once")
# g. a sign-in updates the marker: what came back is forgotten, so losing it again is announced
save(BASE)
r = signin("gmailonly")
ok(r["missing_scopes"] == [CALW] and gcal._marker() == {CALW}, "a sign-in that restores Gmail shrinks the marker")
save(BASE)
clear_notices()
c = check(24)
ok(c["permission_notice"] is True and len(notices()) == 1, "Gmail lost again before the next check: announced")
# f. couldn't check: never complete, and the marker stays as it was
marker_before = gcal._marker()
orig_manifests = google._connector_manifests
google._connector_manifests = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
save(FULL)
c = check(25)
ok(c["scopes_complete"] is False and c["needs_relogin"] is False and c["connectors_checked"] is False
   and c["message"].endswith("couldn't check connectors."), "couldn't check: not complete, not lost")
ok(gcal._marker() == marker_before, "and the loss marker stays as it was")
google._connector_manifests = orig_manifests
# f. a failed calendar request and a missing token don't hide what is missing
save(BASE)
gcal._set_marker(set())
os.environ["RIVIA_GOOGLE_EVENTS_URL"] = "http://127.0.0.1:9/none"
c = check(26)
ok(c["ok"] is False and set(c["missing_scopes"]) == {GMAIL, CALW} and [g["connector"] for g in c["missing_permissions"]] == ["calendar", "gmail"],
   "a failed calendar request still reports the missing permissions")
os.environ["RIVIA_GOOGLE_EVENTS_URL"] = "http://127.0.0.1:%d/events" % httpd.server_address[1]
os.remove(TOKEN_FILE)
c = check(27)
ok(c["ok"] is False and {GMAIL, CALW} <= set(c["missing_scopes"]) and c["scopes_complete"] is False,
   "no token at all: everything is listed as missing")

# the talk items: exactly one per announcement, none duplicated
con = routines._open_rw()
talk = [t for (t,) in con.execute("select topic from talk_queue")]
con.close()
ok(all("need your permission again" in t for t in talk), "talk items are plain notices")

# a. desktop login: the same account check as the phone path
os.environ["RIVIA_LOGIN_EMAIL"] = EMAIL
good_id = id_token()
save(BASE, account=SUB)
ok(gcal._check_desktop_account(good_id) == SUB, "desktop login: the app's account passes and its id is kept")
for bad, why in ((None, "no id_token"),
                 (jwt.encode({"iss": "https://accounts.google.com", "aud": CID, "sub": SUB, "email": "x-" + EMAIL,
                              "email_verified": True, "exp": int(time.time()) + 600}, "k", algorithm="HS256"), "another address"),
                 (id_token("other-" + secrets.token_hex(3)), "another account id than the saved token")):
    try:
        gcal._check_desktop_account(bad)
        code_ = None
    except gcal.GcalError as e:
        code_ = e.code
        SECRETS_SEEN.append(str(e))
    ok(code_ == "wrong_account", "desktop login refuses %s" % why)

# b. desktop login checks what was granted, not what was asked for
seen_state = {}
real_auth, real_wait, real_exch = gcal.authorize_url, gcal.wait_for_redirect, gcal.exchange_code
gcal.authorize_url = lambda redirect, state, challenge, scope=None: seen_state.update(state=state, scope=scope) or "http://x"
gcal.wait_for_redirect = lambda q, timeout=None, stdin=None: {"code": "c", "state": seen_state["state"]}
gcal.exchange_code = lambda *a, **k: {"refresh_token": "1//d", "access_token": "a", "expires_in": 3600,
                                     "scope": ID + google.SCOPE_READ}
save(FULL)
try:
    gcal.google_login(open_browser=False, timeout=1)
    code_ = None
except gcal.GcalError as e:
    code_ = e.code
ok(code_ == "missing_scopes" and GMAIL in saved()["scope"], "a partial grant without drive.file never replaces a working token")
ok("openid" in seen_state["scope"] and "email" in seen_state["scope"].split(), "with an app account set, the desktop sign-in asks for the identity too")
gcal.authorize_url, gcal.wait_for_redirect, gcal.exchange_code = real_auth, real_wait, real_exch
os.environ.pop("RIVIA_LOGIN_EMAIL")
os.environ["RIVIA_LOGIN_EMAIL"] = EMAIL

# ── the base set missing keeps the old daily notice ──
google.save_tokens({"refresh_token": "1//x", "access_token": "", "expiry": 0, "scope": google.SCOPE_READ})
c = check(11)
ok(c["needs_relogin"] is True and "Drive backup scope" in c["message"], "base permission missing: the old message")

# ── the talk item ──
import rivia_speak as speak
import rivia_routines as routines
con = routines._open_rw()
rows = con.execute("select topic, source from talk_queue").fetchall()
con.close()
ok(len(rows) == TALK_OK[0] >= 3 and all(s == "reminder" and "Connectors, then" in t for t, s in rows),
   "exactly one talk item per delivered announcement (%d)" % TALK_OK[0])

# ── the connectors screen and check_myself name the missing permissions ──
save(BASE)
import rivia_connectors_app as capp
payload = capp._screen_with_permissions()
ok(set(payload) == {"ok", "connectors", "pending_count", "missing_permissions", "missing_scopes", "needed_scopes",
                   "connectors_checked", "google_signed_in"}, "the connectors screen has exactly its old fields plus the new ones")
ok({x for g in payload["missing_permissions"] for x in g["scopes"]} == {GMAIL, CALW} and payload["connectors_checked"] is True,
   "and names every missing scope in full")
ok(payload["missing_scopes"] == payload["needed_scopes"] and {GMAIL, CALW} < set(payload["needed_scopes"]), "the app asks Google for all that are needed")
ok([g["connector"] for g in payload["missing_permissions"]] == ["calendar", "gmail"], "by connector")

# ── one permission is added later: the app asks Google for its base set plus missing_scopes, and Google gives what was asked for, no more ──
save(BASE + " " + GMAIL)           # Gmail was there, calendar changes came later
shown = capp._screen_with_permissions()
ok([g["connector"] for g in shown["missing_permissions"]] == ["calendar"], "he sees the one that is missing")
SCOPES_BY_KIND["asked"] = " ".join(dict.fromkeys((BASE + " " + " ".join(shown["missing_scopes"])).split()))
r = signin("asked")
ok(r["kept"] is False and {GMAIL, CALW} <= set(saved()["scope"].split()), "he approves it, and it is really there, beside the ones he had")
ok(r["missing_permissions"] == [] and capp._screen_with_permissions()["missing_scopes"] == [], "nothing is asked for any more")
save(BASE)
import rivia_admin as admin
gs = admin._google_status()
ok(gs["signed_in"] is True and gs["needs_relogin"] is True and len(gs["missing_permissions"]) == 2,
   "check_myself's Google part says what is missing")

# ── the POST /phone/v1/login reply is JSON-safe and holds no secret ──
reply = signin("base")
text = json.dumps(reply)
allout = OUT.getvalue() + text + "".join(json.dumps(x) for x in notices()) + json.dumps(c) + json.dumps(payload) + json.dumps(gs) + json.dumps(talk) + " ".join(c.get("message", "") for c in (c,))
leaks = [s for s in SECRETS_SEEN + [EMAIL, CID, CSEC] if s and s != reply.get("app_token") and s in allout]
ok(not leaks, "no code, token, client id, secret or email in any reply, log or notice")
ok(reply["app_token"] not in OUT.getvalue(), "the app token is not in the log")
# ── T253 note1: the files rules allow exactly the Drive list of her own files and FORMULA on sheet writes ──
import sqlite3 as _sq
_lq = ("mimeType = 'application/vnd.google-apps.document' or mimeType = 'application/vnd.google-apps.spreadsheet'"
       " or mimeType = 'application/vnd.google-apps.presentation'")
_lf = "nextPageToken,files(id,name,trashed,modifiedTime,webViewLink)"
_lp = {"q": _lq, "fields": _lf, "pageSize": "200"}
_lurl = "https://www.googleapis.com/drive/v3/files"


def _pol(meth, url, params=None):
    return google._check_connector_url_policy("files", meth, url, params, True)[0]


ok(_pol("GET", _lurl, _lp) is None, "note1: the exact Drive list is allowed")
ok(_pol("GET", _lurl, dict(_lp, pageToken="abc")) is None, "note1: the exact Drive list with a pageToken is allowed")
for _prm, _label in ((dict(_lp, q=_lq.replace("presentation", "presentatio")), "one changed character in q"),
                     (dict(_lp, fields=_lf.replace("modifiedTime", "modifiedTim")), "one changed character in fields"),
                     (dict(_lp, pageSize="201"), "another pageSize"),
                     ({k: v for k, v in _lp.items() if k != "fields"}, "no fields"),
                     (dict(_lp, corpora="allDrives"), "an extra param")):
    ok(_pol("GET", _lurl, _prm) is not None, "note1: Drive list refused: %s" % _label)
ok(_pol("POST", _lurl, _lp) is not None, "note1: POST on the Drive list is refused")
ok(_pol("GET", _lurl + "/some_file_id_1", _lp) is not None, "note1: the per-file metadata call keeps its own exact fields")
_fdir = os.path.join(os.environ["RIVIA_DIR"], "connectors", "files")
os.makedirs(_fdir, exist_ok=True)
_fc = _sq.connect(os.path.join(_fdir, "files.db"))
_fc.execute("create table if not exists files(id text primary key, kind text)")
_fc.execute("insert or replace into files values ('own_doc_0001', 'doc')")
_fc.execute("insert or replace into files values ('own_sheet_0001', 'sheet')")
_fc.commit()
_fc.close()
_ans = google._filter_drive_list({"files": [{"id": "own_doc_0001", "name": "Mine"},
                                            {"id": "backup_live_0001", "name": "rivia-backup.tgz"},
                                            {"id": "older_doc_0001", "name": "Old"}], "nextPageToken": "x"})
ok([f["id"] for f in _ans["files"]] == ["own_doc_0001"] and _ans.get("nextPageToken") == "x"
   and "backup" not in json.dumps(_ans) and "Old" not in json.dumps(_ans),
   "note1: a foreign id in Google's list answer never comes through, not even its name: %s" % _ans)
for _meth, _url, _prm, _want in (
        ("PUT", "https://sheets.googleapis.com/v4/spreadsheets/own_sheet_0001/values/A1",
         {"valueInputOption": "USER_ENTERED", "responseValueRenderOption": "FORMULA"}, None),
        ("PUT", "https://sheets.googleapis.com/v4/spreadsheets/own_sheet_0001/values/A1",
         {"valueInputOption": "USER_ENTERED", "responseValueRenderOption": "FORMATTED_VALUE"}, "bad"),
        ("POST", "https://sheets.googleapis.com/v4/spreadsheets/own_sheet_0001/values/A1:append",
         {"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS",
          "responseValueRenderOption": "FORMULA"}, None),
        ("POST", "https://sheets.googleapis.com/v4/spreadsheets/own_sheet_0001/values/A1:append",
         {"valueInputOption": "USER_ENTERED", "responseValueRenderOption": "UNFORMATTED_VALUE"}, "bad")):
    _got = _pol(_meth, _url, _prm)
    ok((_got is None) == (_want is None), "note1: sheet %s responseValueRenderOption=%s %s (%s)"
       % ("PUT" if _meth == "PUT" else "append", _prm["responseValueRenderOption"],
          "allowed" if _want is None else "refused", _got))

# Dec 24: on the tablet's line about 1 in 100 secure connections hangs before anything is sent. Such a call used to end in
# "timeout" for him; it is tried once more, and the request itself is still sent exactly once.
class _Line:
    """Stands in for http.client.HTTPSConnection: `plan` says what each connect() does."""
    plan, made = [], []

    def __init__(self, host, port, timeout=None):
        self.timeout, self.sock, self.sent, self.closed = timeout, None, 0, False
        _Line.made.append(self)

    def connect(self):
        step = _Line.plan.pop(0)
        if step is not None:
            raise step

    def request(self, *a, **k):
        self.sent += 1

    def getresponse(self):
        class R:
            status = 200
            def read(self): return b"{}"
            def getheaders(self): return []
            def getheader(self, n, d=None): return d
        return R()

    def close(self):
        self.closed = True


def _call_with(plan):
    _Line.plan, _Line.made = list(plan), []
    real = google.http.client.HTTPSConnection
    google.http.client.HTTPSConnection = _Line
    try:
        return google._connector_http("PUT", "https://docs.googleapis.com/v1/documents/x", {}, b"{}")[0]
    except Exception as e:  # noqa: BLE001
        return type(e).__name__
    finally:
        google.http.client.HTTPSConnection = real


import ssl
_got = _call_with([TimeoutError("handshake"), None])
ok(_got == 200 and len(_Line.made) == 2 and sum(x.sent for x in _Line.made) == 1 and _Line.made[0].closed and _Line.made[0].timeout < google.CONNECTOR_CONNECT_TIMEOUT,
   "a connection that hangs is given up early and tried once more; the request goes out once: %s, %d lines, first %ss"
   % (_got, len(_Line.made), _Line.made[0].timeout))
_got = _call_with([None])
ok(_got == 200 and len(_Line.made) == 1, "a good connection is used at once")
_got = _call_with([TimeoutError(), TimeoutError()])
ok(_got == "TimeoutError" and len(_Line.made) == 2 and all(x.closed and not x.sent for x in _Line.made), "two in a row are an error as before: %s" % _got)
_got = _call_with([ssl.SSLCertVerificationError("wrong certificate"), None])
ok(_got == "SSLCertVerificationError" and len(_Line.made) == 1, "a wrong certificate is never tried again: %s" % _got)

print("test_google_permissions: all passed")
