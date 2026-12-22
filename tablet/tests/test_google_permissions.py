"""T171: a Google sign-in must never quietly lose permissions.
A saved token with Gmail and calendar-change permission, then a sign-in that returns only the base set: the saved
token stays, the app is told what is missing, the 05:30 check says so once per loss, and no secret is printed.
Fake Google and a throwaway RIVIA_DIR / HOME; never touches ~/rivia or ~/.rivia and never calls Google.
    python test_google_permissions.py
"""
import asyncio, base64, contextlib, glob, hashlib, io, json, os, secrets, stat, sys, tempfile, threading, time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

_salt = secrets.token_bytes(16)
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
BIN = os.path.join(TMP, "bin")
NOTIFY = os.path.join(TMP, "notify.log")
os.makedirs(DOT, mode=0o700)
os.makedirs(BIN)
CID, CSEC = "client-" + secrets.token_hex(4) + ".apps.googleusercontent.com", "csecret-" + secrets.token_hex(8)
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

GMAIL = "https://www.googleapis.com/auth/gmail.readonly"
CALW = "https://www.googleapis.com/auth/calendar.events.owned"
BASE = gcal.SCOPE_ALL
ID = "openid https://www.googleapis.com/auth/userinfo.email "


def ok(cond, label):
    assert cond, label
    print("  ok ·", label)


# ── fake Google: the code's first word picks the scopes; refresh obeys MODE ──
SECRETS_SEEN = []
MODE = {"refresh": "ok"}
SEEN = []


def id_token():
    tok = jwt.encode({"iss": "https://accounts.google.com", "aud": CID, "sub": "1", "email": EMAIL,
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
            if MODE["refresh"] == "ok":
                access = "ya29.refreshed-" + secrets.token_hex(6)
                SECRETS_SEEN.append(access)
                status, obj = 200, {"access_token": access, "expires_in": 3599, "token_type": "Bearer"}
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


def save(scope, refresh="1//saved-refresh-"):
    r = refresh + secrets.token_hex(4)
    SECRETS_SEEN.append(r)
    google.save_tokens({"refresh_token": r, "access_token": "", "expiry": 0, "scope": scope, "token_type": "Bearer"})
    return r


def saved():
    return json.load(open(TOKEN_FILE))


def signin(kind):
    SECRETS_SEEN.append("code-" + kind)
    with contextlib.redirect_stderr(OUT):
        return al.login("%s-%s" % (kind, secrets.token_urlsafe(16)), mint)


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
ok(open(TOKEN_FILE, "rb").read() == before and saved()["refresh_token"] == old_refresh, "the saved token file is untouched")
ok(len(glob.glob(TOKEN_FILE + ".bak-*")) == n_backups, "nothing was replaced, so no backup was needed")
ok(google.REQUIRED_SCOPES[1] in saved()["scope"], "the backup's permission (drive.file) is still there")
ok({"ok", "app_token", "expires_in"} <= set(r) and r["expires_in"] == 365 * 86400, "every field the app has today is still there")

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
ok(len(rows) >= 3 and all(s == "reminder" and "Connectors, then" in t for t, s in rows[:3]), "each announcement put one talk item in the queue")

# ── the connectors screen and check_myself name the missing permissions ──
save(BASE)
import rivia_connectors_app as capp
payload = capp._screen_with_permissions()
ok(payload["ok"] is True and "connectors" in payload and "pending_count" in payload, "the connectors screen keeps its fields")
ok(set(payload["missing_scopes"]) == {GMAIL, CALW} and payload["needed_scopes"] and payload["connectors_checked"] is True,
   "and names every missing scope in full")
ok([g["connector"] for g in payload["missing_permissions"]] == ["calendar", "gmail"], "by connector")
import rivia_admin as admin
gs = admin._google_status()
ok(gs["signed_in"] is True and gs["needs_relogin"] is True and len(gs["missing_permissions"]) == 2,
   "check_myself's Google part says what is missing")

# ── the POST /phone/v1/login reply is JSON-safe and holds no secret ──
reply = signin("base")
text = json.dumps(reply)
allout = OUT.getvalue() + text + "".join(json.dumps(x) for x in notices()) + json.dumps(c) + json.dumps(payload) + json.dumps(gs)
leaks = [s for s in SECRETS_SEEN + [EMAIL, CID, CSEC] if s and s != reply.get("app_token") and s in allout]
ok(not leaks, "no code, token, client id, secret or email in any reply, log or notice")
ok(reply["app_token"] not in OUT.getvalue(), "the app token is not in the log")
print("test_google_permissions: all passed")
