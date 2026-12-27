"""Google scopes and the Drive backup (every part of Rivia, its archives, the model, RESTORE.md and images).
Throwaway RIVIA_DIR / tokens; never touches ~/rivia or ~/.rivia.
    python test_drive_backup.py
"""
import base64, hashlib, json, os, secrets, sys, tempfile, threading, time
import sqlite3 as _sq
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot-rivia")
os.makedirs(DOT, mode=0o700)
_salt = secrets.token_bytes(16)
os.environ.update(
    HOME=TMP,
    RIVIA_DIR=os.path.join(TMP, "rivia"),
    RIVIA_DOTDIR=DOT,
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin_token"),
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_GOOGLE_CLIENT_ID="test-client-id",
    RIVIA_GOOGLE_CLIENT_SECRET="test-client-secret",
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ISSUER="https://mcp.rivia.observer",
    RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_PASS_HASH=_salt.hex() + "$" + hashlib.scrypt(b"x" * 16, salt=_salt, n=2**14, r=8, p=1).hex(),
    RIVIA_TOTP_SECRET=base64.b32encode(secrets.token_bytes(20)).decode().rstrip("="),
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_CODE_DIR=os.path.join(TMP, "shared", "rivia"),
    RIVIA_CLOUDFLARED_DIR=os.path.join(TMP, "cloudflared"),
    RIVIA_APP_DIR=os.path.join(TMP, "app-src"),
    RIVIA_BIN_DIR=os.path.join(TMP, "bin"),
    RIVIA_EMBED_MODEL=os.path.join(TMP, "models", "embed.gguf"),
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)
import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()


def _w(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode())


CODE = os.environ["RIVIA_CODE_DIR"]
_w(os.path.join(CODE, "rivia_server.py"), "print('server')\n")
_w(os.path.join(CODE, "tests", "test_x.py"), "x = 1\n")
_w(os.path.join(CODE, "docs", "notes.md"), "notes\n")
_w(os.path.join(CODE, "app-token.txt"), "eyJcode.token\n")
_w(os.path.join(CODE, "rivia_server.py.bak-old-1"), "old server\n")
_w(os.path.join(CODE, "tests", "test_x.py.bak-old-1"), "old test\n")
_w(os.path.join(CODE, "__pycache__", "rivia_server.cpython-314.pyc"), b"\0pyc")
_w(os.path.join(TMP, "shared", "rivia.bak-step1", "rivia_server.py"), "step1 server\n")
CF = os.environ["RIVIA_CLOUDFLARED_DIR"]
_w(os.path.join(CF, "config.yml"), "tunnel: abc\ncredentials-file: /x/abc.json\n")
_w(os.path.join(CF, "cert.pem"), "-----BEGIN CERT-----\n")
_w(os.path.join(CF, "abc.json"), '{"TunnelSecret": "s3cret"}')
_w(os.path.join(DOT, ".env"), "RIVIA_JWT_KEY=jwt-secret-value\nRIVIA_SCHED_TIMER=0\n")
_w(os.path.join(DOT, "admin_token"), "admin-token-value\n")
_w(os.path.join(DOT, ".env.bak-old-1"), "RIVIA_JWT_KEY=older\n")
RIVIA = os.environ["RIVIA_DIR"]
SENSING_DBS = ("context.db", "triggers.db")
CONTEXT_EXCLUSION = "~/rivia/context (sensing history: phone state, places, Wi-Fi, motion; Dec 19)"
# Also exercise the private-directory guard in the legacy app data layout.
for folder in (os.path.join(RIVIA, "context"), os.path.join(RIVIA, "apps", "context")):
    os.makedirs(folder)
    for name in SENSING_DBS:
        db = _sq.connect(os.path.join(folder, name))
        db.execute("create table sensing(value text)")
        db.execute("insert into sensing values ('fake sensing data')")
        db.commit()
        db.close()
        _w(os.path.join(folder, name + ".bak-test"), b"fake sensing copy")
_w(os.path.join(RIVIA, "app-token.txt"), "eyJdata.token\n")
_w(os.path.join(RIVIA, "places.json"), "{}\n")  # Zones' file, removed with it: never archived
_w(os.path.join(RIVIA, "places.json.bak-old-1"), "{}\n")
_w(os.path.join(RIVIA, "places.db.bak-old-1"), b"SQLite format 3\0places")
_w(os.path.join(CODE, "rivia_sched.py.bak-old-1"), "old scheduling\n")
_w(os.path.join(CODE, "rivia_planner_tests.py.bak-old-1"), "old planner tests\n")
# Reorganize, step 2: the modules live in core/ doors/ body/ mind/ memory/ under the code folder.
_w(os.path.join(CODE, "core", "rivia_store.py"), "STORE = 1\n")
_w(os.path.join(CODE, "mind", "baseline.py"), "AXES = ()\n")
_w(os.path.join(CODE, "memory", "README.md"), "memory\n")
_w(os.path.join(CODE, "core", "rivia_store.py.bak-old-1"), "old store\n")
_w(os.path.join(CODE, "mind", "rivia_planner.py.bak-old-1"), "old planner\n")  # retired code: never sent
_w(os.path.join(CODE, "doors", "__pycache__", "rivia_admin.cpython-314.pyc"), b"\0pyc")
_w(os.path.join(RIVIA, "logs", "server.log"), "INFO: started\n")
_w(os.path.join(RIVIA, "g2audio", "big.apk"), b"apk")
_w(os.path.join(RIVIA, "core.db.bak-old-1"), b"SQLite format 3\0old")
_w(os.path.join(RIVIA, "progress_overrides.json"), '{"gap.weights.rule_breaks": 0.4}')
_w(os.path.join(RIVIA, "progress_edits.jsonl"), '{"at": 1, "set": {}}\n')
_w(os.path.join(RIVIA, "trust_unlocks.json"), "{}")
_w(os.path.join(RIVIA, "trust_edits.jsonl"), "")
_w(os.path.join(RIVIA, "trust_overrides.json.bak-old-1"), "{}")
APP = os.environ["RIVIA_APP_DIR"]
_w(os.path.join(APP, "app", "src", "Main.kt"), "fun main() {}\n")
_w(os.path.join(APP, "app", "src", "KeystoreCrypto.kt"), "object KeystoreCrypto\n")
_w(os.path.join(APP, "debug.keystore"), b"keystore-bytes")
_w(os.path.join(APP, "local.properties"), "sdk.dir=/x\n")
_w(os.path.join(APP, "app", "build", "out.apk"), b"apk")
_w(os.path.join(APP, ".gradle", "cache.bin"), b"cache")
BIN = os.environ["RIVIA_BIN_DIR"]
_w(os.path.join(BIN, "rivia-agy-backup"), "#!/bin/bash\necho backup\n")
_w(os.path.join(BIN, "rivia-recover"), "#!/bin/bash\necho recover\n")
MODEL = os.environ["RIVIA_EMBED_MODEL"]
_w(MODEL, b"GGUF" + b"\0" * 64)

import rivia_gcal as g
import rivia_tools as _tools



def ok(cond, label):
    assert cond, label
    print("  ok ·", label)


# The backup never creates a DB, so make the parts it should find. Stray retired DBs (scheduler.db, places.db,
# approvals.db) stay on disk through the whole test: opening core.db or backup-state.db must neither read nor
# change scheduler.db, and none of the three may ever be uploaded.
_sched_path = os.path.join(RIVIA, "scheduler.db")
_c = _sq.connect(_sched_path)
_c.execute("create table meta(key text primary key, value text)")
for _k, _v in (("drive_marked", "old-mark"), ("gcal_signin_check_day", "2026-11-30"),
               ("morning_rundown_date", "2026-11-30"), ("selftest", "ok")):
    _c.execute("insert into meta values(?,?)", (_k, _v))
_c.commit()
_c.close()
_sched_before = open(_sched_path, "rb").read()
_tools.open_db().close()
for _n in ("places", "approvals"):
    _c = _sq.connect(os.path.join(RIVIA, _n + ".db"))
    _c.execute("create table t(x)")
    _c.execute("insert into t values (1)")
    _c.commit()
    _c.close()


def touch_db(name, value):
    """Change a DB the way the app would: one new row."""
    c = _sq.connect(os.path.join(RIVIA, name + ".db"))
    c.execute("create table if not exists test_rows(x)")
    c.execute("insert into test_rows values (?)", (value,))
    c.commit()
    c.close()


_state = g._state_db()
_skeys = {r[0] for r in _state.execute("select key from meta")}
_state.close()
ok(_skeys == set() and g.state_meta_readonly("gcal_signin_check_day") is None
   and g.state_meta_readonly("drive_marked") is None,
   "first open of backup-state.db copies nothing from a stray scheduler.db: %s" % sorted(_skeys))
ok(open(_sched_path, "rb").read() == _sched_before,
   "stray scheduler.db is untouched on disk after opening core.db and backup-state.db")


class FakeGoogle:
    def __init__(self):
        self.event_hits = 0
        self.items = [{
            "summary": "Work Shift - HMC",
            "status": "confirmed",
            "start": {"dateTime": "2026-11-16T14:30:00-05:00"},
            "end": {"dateTime": "2026-11-16T22:30:00-05:00"},
        }]
        self.files = {}
        self.uploads = []  # (method, file_id)
        self.copies = []
        self.deletes = []
        self.meta_patches = []
        self.next_id = 1
        self.clock = 0
        self.reject_drive = False

    def _modified(self):
        self.clock += 1
        return "2026-11-15T12:00:%02d.000Z" % self.clock

    def handle_token(self, body):
        form = {k: (v[-1] if v else "") for k, v in parse_qs(body.decode()).items()}
        if form.get("grant_type") == "refresh_token" and form.get("refresh_token") == "refresh-good":
            return 200, {
                "access_token": "access-good", "expires_in": 3600,
                "token_type": "Bearer",
            }
        return 400, {"error": "invalid_grant", "error_description": "expired or revoked"}

    def handle_events(self, headers):
        self.event_hits += 1
        auth = headers.get("Authorization") or headers.get("authorization") or ""
        if not auth.startswith("Bearer "):
            return 401, {"error": {"code": 401, "status": "UNAUTHENTICATED"}}
        return 200, {"items": list(self.items)}

    def handle_drive(self, method, path, headers, body):
        auth = headers.get("Authorization") or headers.get("authorization") or ""
        if not auth.startswith("Bearer "):
            return 401, {"error": {"code": 401, "status": "UNAUTHENTICATED"}}
        if self.reject_drive:
            return 403, {"error": {"code": 403, "status": "PERMISSION_DENIED"}}
        parsed = urlparse(path)
        rest = parsed.path
        prefix = "/upload/drive/v3/files"
        if not rest.startswith(prefix):
            return 404, {"error": "not found"}
        tail = rest[len(prefix):].lstrip("/")
        file_id = tail or None
        if method == "POST":
            if file_id:
                return 400, {"error": "POST does not take a file id"}
            file_id = "drive-file-%d" % self.next_id
            self.next_id += 1
        elif method == "PATCH":
            if not file_id or file_id not in self.files:
                return 404, {"error": "file not found"}
        else:
            return 405, {"error": "method"}
        modified = self._modified()
        name = "unnamed"
        try:  # the multipart body starts with the JSON metadata part (name, mimeType)
            meta = (body or b"").split(b"\r\n\r\n", 1)[1].split(b"\r\n", 1)[0]
            name = json.loads(meta.decode()).get("name") or name
        except Exception:  # noqa: BLE001
            pass
        parents = None
        try:
            parents = json.loads((body or b"").split(b"\r\n\r\n", 1)[1].split(b"\r\n", 1)[0].decode()).get("parents")
        except Exception:  # noqa: BLE001
            pass
        content = b""
        try:  # the media part: after the second part's headers, up to the closing boundary
            boundary = (body or b"").split(b"\r\n", 1)[0]
            content = body.split(boundary)[2].split(b"\r\n\r\n", 1)[1][:-2]
        except Exception:  # noqa: BLE001
            pass
        old = self.files.get(file_id) or {}
        rec = {
            "id": file_id,
            "name": name,
            "modifiedTime": modified,
            "bytes": len(content),
            "content": content,
            "parents": parents if method == "POST" else old.get("parents"),
        }
        self.files[file_id] = rec
        self.uploads.append({"method": method, "id": file_id, "name": name, "modifiedTime": modified,
                             "parents": rec["parents"]})
        return 200, {"id": file_id, "name": rec["name"], "modifiedTime": modified}


    def handle_meta(self, method, path, body):
        """drive/v3/files: create a folder, copy a file, read a file's metadata."""
        rest = urlparse(path).path[len("/drive/v3/files"):].strip("/")
        meta = json.loads(body.decode() or "{}") if body else {}
        if method == "POST" and not rest:
            fid = "drive-folder-%d" % self.next_id
            self.next_id += 1
            self.files[fid] = {"id": fid, "name": meta.get("name"), "mimeType": meta.get("mimeType"),
                               "description": meta.get("description"),
                               "modifiedTime": self._modified(), "bytes": 0, "content": b"",
                               "parents": meta.get("parents")}
            return 200, {"id": fid, "name": meta.get("name")}
        if method == "POST" and rest.endswith("/copy"):
            src = self.files.get(rest[:-len("/copy")])
            if not src:
                return 404, {"error": "not found"}
            fid = "drive-copy-%d" % self.next_id
            self.next_id += 1
            self.files[fid] = dict(src, id=fid, name=meta.get("name"), parents=meta.get("parents"))
            self.copies.append({"from": src["id"], "id": fid, "name": meta.get("name"), "parents": meta.get("parents")})
            return 200, {"id": fid, "name": meta.get("name"), "size": str(src.get("bytes", 0))}
        if method == "GET" and rest in self.files:
            f = self.files[rest]
            return 200, {"id": f["id"], "name": f["name"], "modifiedTime": f.get("modifiedTime") or "2026-11-01T00:00:00.000Z",
                         "size": str(f.get("bytes", 0)), "trashed": False, "parents": f.get("parents") or [],
                         "description": f.get("description")}
        if method == "PATCH" and rest in self.files:
            f = self.files[rest]
            q = {k: v[-1] for k, v in parse_qs(urlparse(path).query).items()}
            self.meta_patches.append({"id": rest, "meta": meta, "add": q.get("addParents"), "remove": q.get("removeParents")})
            if "name" in meta:
                f["name"] = meta["name"]
            if "description" in meta:
                f["description"] = meta["description"]
            if q.get("addParents"):
                drop = set((q.get("removeParents") or "").split(","))
                f["parents"] = [p for p in (f.get("parents") or []) if p not in drop] + [q["addParents"]]
            return 200, {"id": rest, "name": f["name"], "parents": f.get("parents")}
        return 404, {"error": "not found"}


fake = FakeGoogle()


class Handler(BaseHTTPRequestHandler):
    def date_time_string(self, timestamp=None):
        import email.utils
        return email.utils.formatdate(usegmt=True)

    def _send(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n)

    def do_POST(self):
        body = self._read()
        if self.path.startswith("/token"):
            status, obj = fake.handle_token(body)
            self._send(status, obj)
            return
        if "/upload/drive/" in self.path:
            status, obj = fake.handle_drive("POST", self.path, self.headers, body)
            self._send(status, obj)
            return
        if self.path.startswith("/drive/v3/files"):
            status, obj = fake.handle_meta("POST", self.path, body)
            self._send(status, obj)
            return
        self._send(404, {"error": "no post"})

    def do_PATCH(self):
        body = self._read()
        if "/upload/drive/" in self.path:
            status, obj = fake.handle_drive("PATCH", self.path, self.headers, body)
            self._send(status, obj)
            return
        if self.path.startswith("/drive/v3/files"):
            status, obj = fake.handle_meta("PATCH", self.path, body)
            self._send(status, obj)
            return
        self._send(404, {"error": "no patch"})

    def do_GET(self):
        if self.path.startswith("/events"):
            status, obj = fake.handle_events(self.headers)
            self._send(status, obj)
            return
        if self.path.startswith("/drive/v3/files"):
            status, obj = fake.handle_meta("GET", self.path, b"")
            self._send(status, obj)
            return
        self._send(404, {"error": "no get"})

    def do_DELETE(self):
        fake.deletes.append(self.path)
        self._send(405, {"error": "this test's Drive refuses deletes"})

    def log_message(self, *a):
        pass


httpd = HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
port = httpd.server_address[1]
os.environ["RIVIA_GOOGLE_TOKEN_URL"] = "http://127.0.0.1:%d/token" % port
os.environ["RIVIA_GOOGLE_EVENTS_URL"] = "http://127.0.0.1:%d/events" % port
os.environ["RIVIA_GOOGLE_DRIVE_UPLOAD_URL"] = "http://127.0.0.1:%d/upload/drive/v3/files" % port
os.environ["RIVIA_GOOGLE_DRIVE_FILES_URL"] = "http://127.0.0.1:%d/drive/v3/files" % port


def save_token(scope):
    g.save_tokens({
        "refresh_token": "refresh-good",
        "access_token": "access-good",
        "expiry": time.time() + 3600,
        "scope": scope,
        "token_type": "Bearer",
    })
    g.reset_clock()


def sh_sched(*args):
    import subprocess
    env = os.environ.copy()
    env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        ["bash", _paths.rivia_sh(), "sched", *args],
        capture_output=True, text=True, env=env, cwd=str(_paths.CODE),
    )


# ── scopes: google-login requests calendar read and drive.file; a read-only token still reads ──
ok(g.login_scope() == g.SCOPE_ALL, "google-login requests calendar read and drive.file")
ok(set(g.SCOPE_ALL.split()) == set(g.SCOPES_WRITE), "SCOPE_ALL is the write set")
save_token(g.SCOPE_READ)
events = g.cmd_events("2026-11-16")
ok(events["ok"] is True and events["events"], "events still work with a read-only token")
ok(g.SCOPE_READ in (events.get("scopes") or [])
   and events.get("scopes_complete") is False,
   "events status lists the granted read scope and is not complete")
ok(fake.event_hits >= 1, "the calendar read reached the mocked Google API")

# backup with a read-only token is a clear needs-re-sign-in error, not a crash
crashed = False
try:
    denied = g.run_drive_backup()
except Exception as e:  # noqa: BLE001
    crashed = type(e).__name__
    denied = None
ok(crashed is False, "backup with a read-only token does not crash")
ok(denied and denied["ok"] is False and denied["error"]["code"] == "needs_relogin",
   "backup without Drive scope returns needs_relogin")
ok("google-login" in denied["error"]["msg"] and "--write" not in denied["error"]["msg"]
   and "calendar" not in denied["error"]["msg"].lower(),
   "the needs-re-sign-in error tells you to run google-login and asks only for the Drive scope")
ok(denied.get("uploaded") is False and not fake.uploads,
   "a missing-scope backup does not upload")
# reads still work after the refused backup; the read-only token was not overwritten
events2 = g.cmd_events("tomorrow")
ok(events2["ok"] is True, "calendar reads keep working after a refused backup")
saved = json.load(open(os.environ["RIVIA_GOOGLE_TOKEN_PATH"]))
ok(saved["refresh_token"] == "refresh-good" and g.SCOPE_DRIVE_FILE not in (saved.get("scope") or ""),
   "the live read-only token was left in place")

# ── with all three scopes, the first backup sends every part ──
save_token(g.SCOPE_ALL)
# The last Drive copies of the retired DBs: rivia-scheduler.db in Jordan's Rivia folder (never moved, renamed or
# updated) and rivia-places.db / rivia-approvals.db in Live. The backup must leave all three exactly as they are.
fake.files["legacy-file"] = {"id": "legacy-file", "name": "rivia-scheduler.db", "modifiedTime": "", "bytes": 0,
                             "content": b"old", "parents": ["jordans-rivia-folder"]}
g._meta_set("drive_file_id", "legacy-file")
g._meta_set("drive_file_id.scheduler", "legacy-file")
for _n in ("places", "approvals"):
    fake.files["old-" + _n] = {"id": "old-" + _n, "name": "rivia-%s.db" % _n, "modifiedTime": "", "bytes": 0,
                               "content": b"old", "parents": ["my-drive-root"]}
    g._meta_set("drive_file_id." + _n, "old-" + _n)
retired_before = {k: dict(fake.files[k]) for k in ("legacy-file", "old-places", "old-approvals")}
# Before Dec 5: a History Ledger without the Rivia-managed mark, and rivia-logs.tar.gz at the top of My Drive.
fake.files["old-ledger"] = {"id": "old-ledger", "name": "Rivia (History Ledger)", "mimeType": "application/vnd.google-apps.folder",
                            "modifiedTime": "", "bytes": 0, "content": b"", "parents": ["jordans-rivia-folder"]}
g._meta_set("drive_ledger_folder_id", "old-ledger")
fake.files["old-logs"] = {"id": "old-logs", "name": "rivia-logs.tar.gz", "modifiedTime": "", "bytes": 0, "content": b"",
                          "parents": ["my-drive-root"]}
g._meta_set("drive_file_id.logs", "old-logs")
first = g.run_drive_backup()
ok(first["ok"] is True and first["uploaded"] is True, "first backup uploads")
by_db = {f["db"]: f for f in first["files"]}
ok(set(by_db) == {"core", "auth", "code", "secrets", "logs", "app", "embed-model", "restore"},
   "every part's DB, the code, secrets, logs and app archives, the model and RESTORE.md are backed up: %s"
   % sorted(by_db))
live_id = first.get("live_folder_id")
ledger_id = first.get("ledger_folder_id")
folders = {f["id"]: f for f in fake.files.values() if f.get("mimeType") == "application/vnd.google-apps.folder"}
ok(live_id in folders and folders[live_id]["name"] == "Rivia (Live) [Rivia-managed]"
   and "Rivia-managed" in (folders[live_id].get("description") or ""),
   "the Live folder is made, named and described as Rivia-managed")
ok(ledger_id == "old-ledger" and folders["old-ledger"]["name"] == "Rivia (History Ledger) [Rivia-managed]"
   and "Rivia-managed" in (folders["old-ledger"].get("description") or "")
   and folders["old-ledger"]["parents"] == ["jordans-rivia-folder"],
   "the existing History Ledger is kept by id, renamed with the mark, and left where Jordan put it")
ok(len(folders) == 2, "only one new folder is made")
main = {fake.files[u["id"]]["name"] for u in fake.uploads if fake.files[u["id"]].get("parents") == [live_id]}
ok(main == {"rivia-core.db", "rivia-auth.db", "rivia-code.tar.gz",
            "rivia-secrets.tar.gz", "rivia-logs.tar.gz", "rivia-app.tar.gz", "rivia-embed-model.gguf", "RESTORE.md"},
   "each goes to its own Drive file in the Live folder: %s" % sorted(main))
ok(fake.files["old-logs"]["parents"] == [live_id] and "rivia-logs.tar.gz" in first.get("moved", []),
   "a file from before the Live folder is moved into it (same id), out of the top of My Drive")
ok(all(fake.files[k] == retired_before[k] for k in retired_before)
   and not [p for p in fake.meta_patches if p["id"] in retired_before]
   and not [u for u in fake.uploads if u["id"] in retired_before or u["name"] in
            ("rivia-scheduler.db", "rivia-places.db", "rivia-approvals.db")],
   "the retired DBs' Drive copies (rivia-scheduler.db, rivia-places.db, rivia-approvals.db) are not updated, moved "
   "or renamed, though their local files are still there")
ok(fake.files[by_db["restore"]["drive_file_id"]]["content"].startswith(b"# Restore Rivia"), "RESTORE.md goes up")
ok([u for u in fake.uploads if u["name"] == "RESTORE.md"] and b"today.db" not in
   b"".join(l.encode() for l in g.restore_text().splitlines() if not l.startswith("- ~/rivia/today.db")),
   "RESTORE.md names today.db only in its not-backed-up list")
ok(fake.files[by_db["embed-model"]["drive_file_id"]]["content"] == open(MODEL, "rb").read(),
   "the embedding model goes up whole")
ok(not os.path.exists(os.path.join(RIVIA, "emotion.db")) and not os.path.exists(os.path.join(RIVIA, "body.db"))
   and not os.path.exists(os.path.join(RIVIA, ".adaptive")),
   "a missing emotion.db, body.db or .adaptive folder is skipped, never created")
ok(sorted(u["method"] for u in fake.uploads if u["name"] != "rivia-logs.tar.gz"
          and u.get("parents") == [live_id]) == ["POST"] * 7,
   "the other seven are created (POST) in the Live folder")
ok([c["from"] for c in fake.copies] == ["old-logs"] and all(c["parents"] == [ledger_id] for c in fake.copies),
   "the old rivia-logs.tar.gz is copied into the History Ledger before it is updated; nothing retired is")
in_ledger = sorted(u["name"] for u in fake.uploads if u.get("parents") == [ledger_id])
ok(not any(db in u["name"] for u in fake.uploads for db in SENSING_DBS)
   and not any(db in item["name"] for item in first["ledger"] for db in SENSING_DBS),
   "sensing databases and their .bak copies stay off Drive and out of the History Ledger")
ok(in_ledger == sorted(["code rivia_server.py.bak-old-1", "code-tests test_x.py.bak-old-1", "data core.db.bak-old-1",
                        "code-core rivia_store.py.bak-old-1",
                        "data trust_overrides.json.bak-old-1", "dotdir .env.bak-old-1", "shared rivia.bak-step1.tar.gz"]),
   "every .bak* copy (and the old rivia.bak-* folder) goes into the History Ledger once, except copies of the "
   "retired DBs, places.json and the removed scheduling code: %s" % in_ledger)
_baks = {b[0]: b for b in g.bak_items()}
ok("code-core/rivia_store.py.bak-old-1" in _baks
   and _baks["code-core/rivia_store.py.bak-old-1"][2] == os.path.join(CODE, "core", "rivia_store.py.bak-old-1")
   and _baks["code-core/rivia_store.py.bak-old-1"][3] is False,
   "bak_items lists a .bak of a module in its folder (core/), labelled code-core")
ok(not [k for k in _baks if "rivia_planner" in k or "rivia_sched" in k],
   "a .bak of retired code in a module folder is still never listed")
_saved_code_dir = os.environ.pop("RIVIA_CODE_DIR")
try:
    import rivia_paths as _rp
    ok(g._code_dir() == _rp.CODE_ROOT and os.path.isfile(os.path.join(g._code_dir(), "rivia_server.py"))
       and os.path.isdir(os.path.join(g._code_dir(), "core")),
       "without RIVIA_CODE_DIR the code folder is the code root (rivia_server.py, core/ ...), not core/")
finally:
    os.environ["RIVIA_CODE_DIR"] = _saved_code_dir


def tar_names(file_id):
    import io, tarfile
    with tarfile.open(fileobj=io.BytesIO(fake.files[file_id]["content"])) as t:
        return {m.name: t.extractfile(m).read() for m in t.getmembers()}


code_tar = tar_names(by_db["code"]["drive_file_id"])
for kind in g.ARCHIVES:
    archive = tar_names(by_db[kind]["drive_file_id"])
    included, excluded = archive["MANIFEST.txt"].decode().split("Not backed up anywhere:\n", 1)
    ok(CONTEXT_EXCLUSION in excluded
       and not any(db in included or any(db in member for member in archive) for db in SENSING_DBS),
       "%s archive excludes sensing databases and documents the exclusion" % kind)
restore = fake.files[by_db["restore"]["drive_file_id"]]["content"].decode()
included, excluded = restore.split("## Not included\n", 1)
ok(CONTEXT_EXCLUSION in excluded and not any(db in included for db in SENSING_DBS),
   "RESTORE.md lists context only under exclusions")
ok({"home-bin/rivia-agy-backup", "home-bin/rivia-recover", "setup/packages.txt"} <= set(code_tar),
   "rivia-code.tar.gz has the ~/bin scripts and the package list")
app_tar = tar_names(by_db["app"]["drive_file_id"])
ok({"app/app/src/Main.kt", "app/app/src/KeystoreCrypto.kt"} <= set(app_tar)
   and not [n for n in app_tar if "keystore" in n.lower() and not n.endswith(".kt") or "local.properties" in n
            or "/build/" in n or ".gradle" in n],
   "rivia-app.tar.gz has the app source, without its signing key, local.properties or build output: %s" % sorted(app_tar))
ok({"MANIFEST.txt", "code/rivia_server.py", "code/tests/test_x.py", "code/docs/notes.md",
    "config/cloudflared-config.yml"} <= set(code_tar),
   "rivia-code.tar.gz has the code folder and cloudflared config.yml")
ok({"code/core/rivia_store.py", "code/mind/baseline.py", "code/memory/README.md"} <= set(code_tar)
   and code_tar["code/core/rivia_store.py"] == b"STORE = 1\n",
   "rivia-code.tar.gz has the files in the module folders (core/, mind/, memory/) under code/<folder>/")
ok(not [n for n in code_tar if "places.json" in n], "places.json (Zones, removed) is never archived")
ok({"state/progress_overrides.json", "state/progress_edits.jsonl", "state/trust_unlocks.json",
    "state/trust_edits.jsonl"} <= set(code_tar) and "state/places.json" not in code_tar,
   "rivia-code.tar.gz has the app's settings and edit logs (Step 5 progress_*, Step 6 trust_*) under state/")
ok(code_tar["state/progress_overrides.json"] == b'{"gap.weights.rule_breaks": 0.4}', "the settings file goes in whole")
ok(not [n for n in code_tar if ".bak" in n or "__pycache__" in n or "token" in n or n.endswith(".pem")],
   "rivia-code.tar.gz has no .bak copies, __pycache__ or token/key files")
sec_tar = tar_names(by_db["secrets"]["drive_file_id"])
ok({"secrets/rivia-dotdir/.env", "secrets/rivia-dotdir/admin_token", "secrets/rivia-dotdir/google_token.json",
    "secrets/rivia-data/app-token.txt", "secrets/code/app-token.txt", "secrets/cloudflared/cert.pem",
    "secrets/cloudflared/abc.json", "secrets/cloudflared/config.yml"} <= set(sec_tar),
   "rivia-secrets.tar.gz has the .env, tokens, keys and tunnel credentials")
ok(b"jwt-secret-value" in sec_tar["secrets/rivia-dotdir/.env"], "the .env goes in whole, secrets included")
ok(sec_tar.get("secrets/app/debug.keystore") == b"keystore-bytes", "the app's signing key goes in the secrets archive")
ok(not [n for n in sec_tar if ".bak" in n], "no .bak copies in the secrets archive (they go to the ledger)")
ok(set(tar_names(by_db["logs"]["drive_file_id"])) == {"MANIFEST.txt", "logs/server.log"},
   "rivia-logs.tar.gz has the logs")
ok(not [n for t in (code_tar, sec_tar) for n in t if "g2audio" in n], "g2audio is never backed up")
ok(not fake.deletes, "nothing in Drive is deleted")
fid = by_db["core"]["drive_file_id"]
ok(g.state_meta_readonly("drive_file_id.core") == fid and fid in fake.files, "the core file id is stored in backup-state.db")
n_first = len(fake.uploads)

# run again with no change: nothing uploads
again = g.run_drive_backup()
ok(again["ok"] is True and again["uploaded"] is False, "second backup does not upload")
ok("no changes" in (again.get("message") or again.get("reason") or "").lower(),
   "second backup says nothing new")
ok(len(fake.uploads) == n_first, "no Drive request when nothing changed")

# one new row in core.db: only core.db goes up, to the same file, with a newer modified time
touch_db("core", 1)
touch_db("places", 2)  # a retired DB changing locally still sends nothing
n_first = len(fake.uploads)
updated = g.run_drive_backup()
ok(updated["ok"] is True and updated["uploaded"] is True, "backup after a change uploads")
ok([f["db"] for f in updated["files"]] == ["core"], "only core.db changed, so only it is uploaded")
ok(updated["files"][0]["drive_file_id"] == fid and fake.uploads[-1]["method"] == "PATCH",
   "the update uses the same Drive file id (PATCH)")
ok(updated["files"][0]["modifiedTime"] > by_db["core"]["modifiedTime"], "the same file id has a newer modified time")
ok(fake.copies[-1]["from"] == fid and fake.copies[-1]["parents"] == [ledger_id]
   and fake.copies[-1]["name"].startswith("rivia-core.db (")
   and [l["kind"] for l in updated["ledger"]] == ["previous version"],
   "the previous rivia-core.db is copied into the History Ledger first, not overwritten")
ok(not [u for u in fake.uploads[n_first:] if u.get("parents") == [ledger_id]], "a .bak copy already in the ledger is not sent again")
ok(len(folders) == 2 and len([f for f in fake.files.values() if f.get("mimeType") == "application/vnd.google-apps.folder"]) == 2,
   "no more folders are made on later runs")

# ── the light backup leaves the app source and the model for the daily run ──
_w(os.path.join(APP, "app", "src", "Main.kt"), "fun main() { println() }\n")
_w(MODEL, b"GGUF" + b"\1" * 64)
n_light = len(fake.uploads)
light = g.run_drive_backup(light=True)
ok(light["ok"] is True and not [f for f in light["files"] if f["db"] in ("app", "embed-model", "restore")],
   "the light backup does not send the app source or the model")
full = g.run_drive_backup()
ok(sorted(f["db"] for f in full["files"]) == ["app", "embed-model"],
   "the next full backup sends the changed app source and model, each to the same file: %s"
   % [f["db"] for f in full["files"]])
ok(all(fake.uploads[i]["method"] == "PATCH" for i in range(n_light, len(fake.uploads))),
   "they update their existing files")

# ── emotion.db, body.db and any other .db in ~/rivia: read-only copies, never changed ──
for _n in ("emotion", "body", "extra"):
    _c = _sq.connect(os.path.join(RIVIA, _n + ".db"))
    _c.execute("create table t(x)")
    _c.execute("insert into t values (1)")
    _c.commit()
    _c.close()
emo_before = open(os.path.join(RIVIA, "emotion.db"), "rb").read()
more = g.run_drive_backup()
ok(more["ok"] is True and {f["db"] for f in more["files"]} == {"emotion", "body", "extra", "restore"},
   "emotion.db, body.db and another .db in ~/rivia are each backed up (and RESTORE.md, which lists them): %s"
   % [f["db"] for f in more["files"]])
ok({f["name"] for f in more["files"]} == {"rivia-emotion.db", "rivia-body.db", "rivia-extra.db", "RESTORE.md"},
   "with their own Drive names")
ok(b"rivia-extra.db" in open(os.path.join(RIVIA, "backup", "RESTORE.md"), "rb").read(), "RESTORE.md names the new DB")
ok(open(os.path.join(RIVIA, "emotion.db"), "rb").read() == emo_before, "emotion.db is unchanged by the backup")

# ── a new row in body.db uploads body.db only ──
touch_db("body", 1)
touch_db("approvals", 1)
forced = g.run_drive_backup()
ok(forced["ok"] is True and [f["db"] for f in forced["files"]] == ["body"],
   "a new body.db row uploads body.db, nothing else (not the changed approvals.db)")
stable = g.run_drive_backup()
ok(stable["ok"] is True and stable["uploaded"] is False, "after that, a quiet run is again a no-op")

# ── images: each goes up once, as its own file, into "images [Rivia-managed]" inside Live; never to the ledger ──
IMG = os.path.join(RIVIA, "images")
pics = {}
for day, seed in (("2026-12-05", b"a"), ("2026-12-05", b"b"), ("2026-12-06", b"c")):
    data = b"\xff\xd8\xff\xe0" + seed * 300
    sha = hashlib.sha256(data).hexdigest()
    _w(os.path.join(IMG, day, sha + ".jpg"), data)
    pics["%s_%s.jpg" % (day, sha)] = data
_w(os.path.join(IMG, "2026-12-06", "notes.txt"), "not an image\n")
_w(os.path.join(IMG, "2026-12-06", "1" * 64 + ".jpg.part"), b"\xff\xd8 half written")
_w(os.path.join(IMG, "not-a-day", "0" * 64 + ".jpg"), b"x")
n_img, n_copies = len(fake.uploads), len(fake.copies)
light_img = g.run_drive_backup(light=True)
ok(light_img["ok"] is True and not light_img.get("images") and len(fake.uploads) == n_img,
   "the light backup does not send images")
pic_run = g.run_drive_backup()
img_folder = pic_run.get("images_folder_id")
ok(pic_run["ok"] is True and sorted(i["name"] for i in pic_run.get("images") or []) == sorted(pics),
   "the first full run uploads each image once, named <day>_<sha256>.jpg: %s" % pic_run.get("images"))
ok(img_folder and fake.files[img_folder]["name"] == "images [Rivia-managed]"
   and fake.files[img_folder]["parents"] == [pic_run["live_folder_id"]]
   and fake.files[img_folder]["description"].startswith("Rivia-managed:"),
   "the images folder is marked Rivia-managed and sits inside the Live folder")
sent = [u for u in fake.uploads[n_img:] if u["name"] in pics]
ok(len(sent) == 3 and all(u["method"] == "POST" and u["parents"] == [img_folder] for u in sent),
   "each image is a new file in the images folder")
ok(all(fake.files[u["id"]]["content"] == pics[u["name"]] for u in sent), "the image bytes arrive unchanged")
ok(len(fake.copies) == n_copies and not [l for l in pic_run["ledger"] if l["name"] in pics],
   "no image goes to the History Ledger")
ok("3 new image(s)" in pic_run["message"], "the message counts the new images")
n_img = len(fake.uploads)
pic_again = g.run_drive_backup()
ok(pic_again["ok"] is True and pic_again["uploaded"] is False and len(fake.uploads) == n_img,
   "the second run uploads 0 images (and nothing else)")
data = b"\xff\xd8\xff\xe0" + b"d" * 300
sha = hashlib.sha256(data).hexdigest()
_w(os.path.join(IMG, "2026-12-06", sha + ".jpg"), data)
os.remove(os.path.join(IMG, "2026-12-05", hashlib.sha256(b"\xff\xd8\xff\xe0" + b"a" * 300).hexdigest() + ".jpg"))
pic_new = g.run_drive_backup()
ok([i["name"] for i in pic_new.get("images") or []] == ["2026-12-06_%s.jpg" % sha]
   and pic_new.get("images_folder_id") == img_folder, "a new image goes up alone, into the same folder")
ok(not fake.deletes and len([f for f in fake.files.values() if f["name"] in pics]) == 3,
   "deleting an image on the tablet never deletes it in Drive")
ok(b"images [Rivia-managed]" in open(os.path.join(RIVIA, "backup", "RESTORE.md"), "rb").read(),
   "RESTORE.md says where the images go")
ok(not [n for k in ("code", "logs") for n, _ in g.archive_entries(k) if n.endswith(".jpg")],
   "images are never put in a tar")
ok(g.run_drive_backup(force=True)["uploaded"] is True, "--force uploads anyway")
n_before = len(fake.uploads)
core_only = g.run_drive_backup(force=True, only=("core",))
ok(core_only["ok"] is True and [f["db"] for f in core_only["files"]] == ["core"],
   "only=('core',) uploads core.db and nothing else")
ok([u["name"] for u in fake.uploads[n_before:]] == ["rivia-core.db"], "only one Drive request, for rivia-core.db")

# ── CLI: rivia sched backup (the command the 05:30 Antigravity run uses) ──
touch_db("core", 2)
save_token(g.SCOPE_ALL)
cli = sh_sched("backup")
ok(cli.returncode == 0, "rivia sched backup exits 0: %s" % cli.stderr)
cli_out = json.loads(cli.stdout)
ok(cli_out["ok"] is True and cli_out["uploaded"] is True and "core" in [f["db"] for f in cli_out["files"]],
   "rivia sched backup uploads the changed core.db: %s" % cli_out.get("files"))
cli2 = sh_sched("backup")
ok(cli2.returncode == 0, "rivia sched backup again exits 0")
cli2_out = json.loads(cli2.stdout)
ok(cli2_out["ok"] is True and cli2_out["uploaded"] is False
   and "no changes" in (cli2_out.get("message") or "").lower(),
   "rivia sched backup with no change reports nothing new")

# ── the retired DBs moved off the tablet (the install moves them to ~/rivia-retired) ──
# Their last Drive copies stay exactly as they are (no update, no ledger copy, no delete), and the backup never
# re-creates the files. Its own notes are in backup-state.db, which is never uploaded.
gone = ("places", "approvals", "scheduler")
for n in gone:
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(os.path.join(RIVIA, n + ".db" + suffix)):
            os.remove(os.path.join(RIVIA, n + ".db" + suffix))
n_up, n_cp = len(fake.uploads), len(fake.copies)
after = g.run_drive_backup(force=True)
ok(after["ok"] is True and not {f["db"] for f in after["files"]} & set(gone),
   "with their DBs deleted, the backup sends neither places, approvals nor scheduler: %s"
   % [f["db"] for f in after["files"]])
ok(not [n for n in gone if os.path.exists(os.path.join(RIVIA, n + ".db"))], "and never re-creates those DB files")
ok(all(fake.files[k] == retired_before[k] for k in retired_before)
   and not [c for c in fake.copies if c["from"] in retired_before]
   and not [u for u in fake.uploads if u["id"] in retired_before] and not fake.deletes,
   "over the whole test their last Drive copies (rivia-scheduler.db too) are left exactly as they were")
ok("backup-state" not in [f["db"] for f in after["files"]], "backup-state.db is never uploaded")
ok(g.state_meta_readonly("drive_file_id.core"), "the backup's notes are still there, in backup-state.db")

# ── mailbox.db retired (old bot door ticket store, Dec 10 2026) ──
# Keep mailbox.db and a .bak copy in RIVIA_DIR, plus an existing rivia-mailbox.db in Drive and its row in
# backup-state.db. Also add memory.db so core, emotion, body, auth, memory and extra.db are all present.
for _n in ("mailbox", "memory"):
    _c = _sq.connect(os.path.join(RIVIA, _n + ".db"))
    _c.execute("create table t(x)")
    _c.execute("insert into t values (1)")
    _c.commit()
    _c.close()
_w(os.path.join(RIVIA, "mailbox.db.bak-20261210"), b"SQLite format 3\0mailbox")
fake.files["old-mailbox"] = {"id": "old-mailbox", "name": "rivia-mailbox.db", "modifiedTime": "", "bytes": 0,
                             "content": b"old", "parents": ["my-drive-root"]}
g._meta_set("drive_file_id.mailbox", "old-mailbox")
mailbox_drive_before = dict(fake.files["old-mailbox"])

names_with_mailbox = g._backup_names()
ok("mailbox" not in names_with_mailbox, "_backup_names excludes retired mailbox.db: %s" % names_with_mailbox)
ok({"core", "emotion", "body", "auth", "memory", "extra"} <= set(names_with_mailbox),
   "_backup_names still includes core, emotion, body, auth, memory and other .db files: %s" % names_with_mailbox)
ok(not [b for b in g.bak_items() if "mailbox" in b[0] or "mailbox" in b[1]],
   "bak_items excludes mailbox.db.bak-<stamp>")

n_mb_up = len(fake.uploads)
mb_run = g.run_drive_backup()
ok(mb_run["ok"] is True and mb_run["uploaded"] is True, "backup runs cleanly with mailbox.db present")
ok("mailbox" not in {f["db"] for f in mb_run["files"]}
   and not [u for u in fake.uploads[n_mb_up:] if "mailbox" in u["name"].lower()],
   "backup uploads no rivia-mailbox.db or mailbox .bak: %s" % [u["name"] for u in fake.uploads[n_mb_up:]])
ok(not [l for l in mb_run["ledger"] if "mailbox" in (l.get("name") or "").lower()],
   "mailbox.db.bak-<stamp> is not sent to the History Ledger")
ok("memory" in {f["db"] for f in mb_run["files"]}
   and any(f["name"] == "rivia-memory.db" for f in mb_run["files"]),
   "memory.db is still backed up as rivia-memory.db")
restore_bytes = open(os.path.join(RIVIA, "backup", "RESTORE.md"), "rb").read()
ok(b"rivia-memory.db" in restore_bytes and b"rivia-mailbox.db" not in restore_bytes,
   "RESTORE.md lists rivia-memory.db and does not list rivia-mailbox.db")

touch_db("mailbox", 2)
mb_quiet = g.run_drive_backup()
ok(mb_quiet["ok"] is True and mb_quiet["uploaded"] is False,
   "a local change to mailbox.db triggers no upload")

n_mb_force = len(fake.uploads)
mb_force = g.run_drive_backup(force=True)
mb_force_dbs = {f["db"] for f in mb_force["files"]}
ok(mb_force["ok"] is True and {"core", "emotion", "body", "auth", "memory", "extra"} <= mb_force_dbs
   and "mailbox" not in mb_force_dbs,
   "force backup still backs up core, emotion, body, auth, memory and extra.db, but not mailbox.db: %s"
   % sorted(mb_force_dbs))
ok(not [u for u in fake.uploads[n_mb_force:] if "mailbox" in u["name"].lower()],
   "force backup uploads no rivia-mailbox.db or mailbox .bak")
ok(fake.files["old-mailbox"] == mailbox_drive_before
   and not [p for p in fake.meta_patches if p["id"] == "old-mailbox"]
   and not [c for c in fake.copies if c["from"] == "old-mailbox"]
   and not [u for u in fake.uploads if u["id"] == "old-mailbox"]
   and not fake.deletes,
   "existing rivia-mailbox.db in Drive is left untouched (no update, move, rename, ledger copy or delete)")
ok(g.state_meta_readonly("drive_file_id.mailbox") == "old-mailbox",
   "drive_file_id.mailbox stays in backup-state.db")

# ── apps: per-app DBs, app .bak* copies, RETIRED_APPS, app code in code archive, private guards ──
_legacy_code_bak = os.path.join(TMP, "legacy-code", "apps", "hello", "hello_app.py.bak-20261210")
_w(_legacy_code_bak, "legacy hello app\n")
os.environ["RIVIA_CODE_DIR"] = os.path.join(TMP, "legacy-code")
try:
    ok(("code-apps-hello/hello_app.py.bak-20261210", "code-apps-hello hello_app.py.bak-20261210",
        _legacy_code_bak, False) in g.bak_items(),
       "legacy code apps/ .bak copies keep the code-apps-<name> labels")
finally:
    os.environ["RIVIA_CODE_DIR"] = CODE

_w(os.path.join(CODE, "connectors", "README.md"), "# connectors\n")
_w(os.path.join(CODE, "connectors", "hello", "manifest.json"), '{"name":"hello"}\n')
_w(os.path.join(CODE, "connectors", "hello", "hello_app.py"), "def greet(): return {'ok': True}\n")
_w(os.path.join(CODE, "connectors", "hello", "hello_app.py.bak-20261210"), "old hello app\n")
_w(os.path.join(CODE, "connectors", "oldapp", "oldapp.py.bak-20261210"), "retired app code bak\n")
_w(os.path.join(CODE, "connectors", "Weird-App", "x.py.bak-20261210"), "odd app code bak\n")

os.makedirs(os.path.join(RIVIA, "apps", "hello", "nested"), mode=0o700, exist_ok=True)
os.makedirs(os.path.join(RIVIA, "apps", "oldapp"), mode=0o700, exist_ok=True)
os.makedirs(os.path.join(RIVIA, "dream_archive"), mode=0o700, exist_ok=True)

_hello_db = os.path.join(RIVIA, "apps", "hello", "hello.db")
_c = _sq.connect(_hello_db)
_c.execute("create table marks(x text)")
_c.execute("insert into marks values ('first')")
_c.commit()
_c.close()

# Nested DB inside an app subfolder must NOT be picked up (non-recursive).
_nested_db = os.path.join(RIVIA, "apps", "hello", "nested", "deep.db")
_c = _sq.connect(_nested_db)
_c.execute("create table t(x)")
_c.execute("insert into t values (1)")
_c.commit()
_c.close()

_w(os.path.join(RIVIA, "apps", "hello", "hello.db.bak-20261210"), b"SQLite format 3\0hello-bak")

# Retired app DB and .bak: never uploaded or sent to Ledger.
_oldapp_db = os.path.join(RIVIA, "apps", "oldapp", "oldapp.db")
_c = _sq.connect(_oldapp_db)
_c.execute("create table t(x)")
_c.execute("insert into t values (1)")
_c.commit()
_c.close()
_w(os.path.join(RIVIA, "apps", "oldapp", "oldapp.db.bak-20261210"), b"SQLite format 3\0oldapp-bak")

# Private day log and dream_archive: still never uploaded, archived or sent to Ledger.
_today_db = os.path.join(RIVIA, "today.db")
_c = _sq.connect(_today_db)
_c.execute("create table events(x)")
_c.execute("insert into events values ('private words')")
_c.commit()
_c.close()
_w(os.path.join(RIVIA, "today.db.bak-20261210"), b"SQLite format 3\0today-bak")
_w(os.path.join(RIVIA, "dream_archive", "2026-12-09.db"), b"SQLite format 3\0dream")
_legacy_notifications = os.path.join(RIVIA, "apps", "notifications")
with open(_today_db, "rb") as _private_db:
    _lines_content = _private_db.read()
_w(os.path.join(_legacy_notifications, "lines.db"), _lines_content)
_w(os.path.join(_legacy_notifications, "lines.db.bak-20261210"), _lines_content)


def check_private_notifications(backup, upload_start, layout):
    uploads = fake.uploads[upload_start:]
    ok(backup["ok"] is True
       and not any("lines.db" in u["name"] for u in uploads)
       and "app/notifications/lines" not in {f["db"] for f in backup["files"]},
       "%s notifications/lines.db and its .bak copy stay off Drive" % layout)
    with open(os.path.join(RIVIA, "backup", "RESTORE.md"), "rb") as restore:
        file_list = restore.read().split(b"## What's here\n", 1)[1].split(b"## Not included\n", 1)[0]
    ok(b"rivia-app-hello-hello.db" in file_list and b"lines.db" not in file_list,
       "%s notifications/lines.db is absent from the RESTORE.md file list" % layout)


_orig_retired_apps = g.RETIRED_APPS
g.RETIRED_APPS = ("oldapp",)
try:
    _app_baks = {b[0]: b for b in g.bak_items()}
    ok("app-hello/hello.db.bak-20261210" in _app_baks
       and _app_baks["app-hello/hello.db.bak-20261210"][1] == "app-hello hello.db.bak-20261210",
       "bak_items lists app .bak* copies with label 'app-<name>'")
    ok("code-apps-hello/hello_app.py.bak-20261210" in _app_baks
       and _app_baks["code-apps-hello/hello_app.py.bak-20261210"][1] == "code-apps-hello hello_app.py.bak-20261210",
       "bak_items lists tablet/connectors/<name>/ .bak* copies with label 'code-apps-<name>'")
    ok(not [k for k in _app_baks if "oldapp" in k or "Weird-App" in k],
       "bak_items excludes retired app and oddly named app .bak* copies")
    ok(not [k for k in _app_baks if "today" in k or "dream_archive" in k],
       "bak_items still excludes today.db and dream_archive")

    _app_names = g._backup_names()
    ok("app/hello/hello" in _app_names, "_backup_names includes ~/rivia/apps/hello/hello.db: %s" % _app_names)
    ok(not [n for n in _app_names if "nested" in n or "deep" in n], "_backup_names is non-recursive inside app folders")
    ok(not [n for n in _app_names if "oldapp" in n], "_backup_names excludes RETIRED_APPS")
    ok(not [n for n in _app_names if "today" in n or "dream" in n], "_backup_names still excludes today.db")

    n_app_up = len(fake.uploads)
    app_run = g.run_drive_backup()
    ok(app_run["ok"] is True and app_run["uploaded"] is True, "backup with app DB runs cleanly")
    app_by_db = {f["db"]: f for f in app_run["files"]}
    ok("app/hello/hello" in app_by_db and app_by_db["app/hello/hello"]["name"] == "rivia-app-hello-hello.db",
       "app DB is uploaded as rivia-app-<name>-<db>.db: %s" % app_run["files"])
    hello_fid = app_by_db["app/hello/hello"]["drive_file_id"]
    ok(fake.files[hello_fid]["parents"] == [live_id], "app DB goes into the Live folder")
    ok(any(l["name"] == "app-hello hello.db.bak-20261210" and l["kind"] == ".bak copy" for l in app_run["ledger"]),
       "app .bak* copy goes to the History Ledger: %s" % app_run["ledger"])
    ok(any(l["name"] == "code-apps-hello hello_app.py.bak-20261210" and l["kind"] == ".bak copy" for l in app_run["ledger"]),
       "app code .bak* copy (code-apps-<name>) goes to the History Ledger: %s" % app_run["ledger"])
    ok("code" in app_by_db, "code archive updated when tablet/connectors/ code was added")
    app_code_tar = tar_names(app_by_db["code"]["drive_file_id"])
    ok({"code/connectors/README.md", "code/connectors/hello/manifest.json",
        "code/connectors/hello/hello_app.py"} <= set(app_code_tar),
       "tablet/connectors/ code is included automatically in rivia-code.tar.gz")
    restore_app = open(os.path.join(RIVIA, "backup", "RESTORE.md"), "rb").read()
    ok(b"rivia-app-hello-hello.db" in restore_app and b"~/rivia/connectors/<connector>/<db>.db" in restore_app,
       "RESTORE.md documents restoring app DBs and lists rivia-app-hello-hello.db")

    # Never uploaded: retired app, today.db, dream_archive, retired DBs.
    recent_names = [u["name"] for u in fake.uploads[n_app_up:]]
    check_private_notifications(app_run, n_app_up, "legacy incremental backup")
    ok(not [n for n in recent_names if "oldapp" in n.lower() or "today" in n.lower()
            or "dream" in n.lower() or "deep" in n.lower()],
       "neither retired app, nested DB, today.db nor dream_archive was uploaded: %s" % recent_names)
    ok(not [n for n in app_code_tar if "today" in n.lower() or "dream_archive" in n.lower()],
       "today.db and dream_archive are not in the code archive")

    # Second run with no changes: app DB is not re-uploaded.
    n_app_quiet = len(fake.uploads)
    app_quiet = g.run_drive_backup()
    ok(app_quiet["ok"] is True and app_quiet["uploaded"] is False and len(fake.uploads) == n_app_quiet,
       "unchanged app DB is not uploaded a second time")

    # Change hello.db (and also change retired oldapp.db and today.db): only hello.db uploads, Ledger-first.
    _c = _sq.connect(_hello_db)
    _c.execute("insert into marks values ('second')")
    _c.commit()
    _c.close()
    _c = _sq.connect(_oldapp_db)
    _c.execute("insert into t values (2)")
    _c.commit()
    _c.close()
    _c = _sq.connect(_today_db)
    _c.execute("insert into events values ('more private words')")
    _c.commit()
    _c.close()

    n_app_chg = len(fake.uploads)
    n_app_cp = len(fake.copies)
    app_chg = g.run_drive_backup()
    ok(app_chg["ok"] is True and app_chg["uploaded"] is True
       and [f["db"] for f in app_chg["files"]] == ["app/hello/hello"]
       and app_chg["files"][0]["drive_file_id"] == hello_fid
       and fake.uploads[-1]["method"] == "PATCH",
       "changed app DB updates the same Drive file id via PATCH and ignores retired app / today.db")
    ok(len(fake.copies) == n_app_cp + 1 and fake.copies[-1]["from"] == hello_fid
       and fake.copies[-1]["parents"] == [ledger_id]
       and fake.copies[-1]["name"].startswith("rivia-app-hello-hello.db ("),
       "previous app DB version is copied to the History Ledger before PATCH")

    # Force backup still excludes retired apps, today.db, dream_archive and RETIRED_DBS.
    n_app_force = len(fake.uploads)
    app_force = g.run_drive_backup(force=True)
    check_private_notifications(app_force, n_app_force, "legacy forced backup")
    force_dbs = {f["db"] for f in app_force["files"]}
    ok(app_force["ok"] is True and "app/hello/hello" in force_dbs
       and not [d for d in force_dbs if "oldapp" in d or "today" in d or d in g.RETIRED_DBS],
       "force backup uploads hello app DB and still excludes retired apps, today.db and retired DBs")
    ok(not [u for u in fake.uploads[n_app_force:] if "oldapp" in u["name"].lower()
            or "today" in u["name"].lower() or "dream" in u["name"].lower()],
       "force backup uploads nothing for retired apps, today.db or dream_archive")

    # Round 2 (Item 2): corrupt app DB + oddly named app folder / DB / .bak are skipped while core & code upload.
    _w(os.path.join(RIVIA, "apps", "corrupt_app", "corrupt_app.db"), b"not a valid sqlite database")
    _w(os.path.join(RIVIA, "apps", "Weird-App", "weird.db"), b"SQLite format 3\0odd")
    _w(os.path.join(RIVIA, "apps", "Weird-App", "weird.db.bak-20261210"), b"SQLite format 3\0odd-bak")
    _w(os.path.join(RIVIA, "apps", "hello", "Bad-Name.db"), b"SQLite format 3\0odd-db")
    _w(os.path.join(RIVIA, "apps", "hello", "Bad-Name.db.bak-20261210"), b"SQLite format 3\0odd-db-bak")
    touch_db("core", 99)
    _w(os.path.join(CODE, "connectors", "hello", "hello_app.py"), "def greet(): return {'ok': True, 'v': 2}\n")

    n_rob = len(fake.uploads)
    rob = g.run_drive_backup()
    rob_dbs = {f["db"] for f in rob["files"]}
    ok(rob["ok"] is True and rob["uploaded"] is True and {"core", "code"} <= rob_dbs,
       "backup still uploads core DB and code archive despite corrupt app DB and odd app folder: %s" % sorted(rob_dbs))
    ok(any(s.get("key") == "app/corrupt_app/corrupt_app" and s.get("error") == "DatabaseError"
           for s in rob.get("skipped") or []),
       "corrupt app DB is recorded in out['skipped'] with key and exception type: %s" % rob.get("skipped"))
    ok(rob.get("skipped_invalid", 0) >= 3,
       "oddly named app folder, odd DB filename and odd .bak are silently skipped and counted: %r"
       % rob.get("skipped_invalid"))
    rob_names = [u["name"] for u in fake.uploads[n_rob:]]
    ok(not [n for n in rob_names if "corrupt_app" in n or "Weird-App" in n or "Bad-Name" in n],
       "nothing uploaded for corrupt app DB or oddly named app folders/files: %s" % rob_names)

    # An upload failure on one app DB is also caught and recorded in skipped without stopping core.db.
    _c = _sq.connect(_hello_db)
    _c.execute("insert into marks values ('third')")
    _c.commit()
    _c.close()
    touch_db("core", 100)
    _orig_upload = g.upload_drive_file
    def _flaky_upload(path, *, file_id=None, name=None, token=None, parents=None, mime=None):
        if name == "rivia-app-hello-hello.db":
            raise g.GcalError("drive_http", "simulated app db upload failure", step="drive")
        return _orig_upload(path, file_id=file_id, name=name, token=token, parents=parents, mime=mime)
    g.upload_drive_file = _flaky_upload
    try:
        up_rob = g.run_drive_backup()
    finally:
        g.upload_drive_file = _orig_upload
    ok(up_rob["ok"] is True and "core" in {f["db"] for f in up_rob["files"]}
       and any(s.get("key") == "app/hello/hello" and s.get("error") == "GcalError" for s in up_rob.get("skipped") or []),
       "failed app DB upload is recorded in out['skipped'] while core DB still uploads: %s" % up_rob.get("skipped"))

    # Leave the legacy hello folder in place while the new one takes over.
    _new_hello = os.path.join(RIVIA, "connectors", "hello")
    os.makedirs(_new_hello)
    with _sq.connect(os.path.join(_new_hello, "hello.db")) as _c:
        _c.execute("create table marks(x)")
        _c.execute("insert into marks values ('new connector folder')")
    _c.close()
    _w(os.path.join(RIVIA, "apps", "hello", "legacy.db"), _lines_content)
    _new_bak = os.path.join(_new_hello, "hello.db.bak-20261210")
    _w(_new_bak, b"SQLite format 3\0new-hello-bak")
    os.rename(_legacy_notifications, os.path.join(RIVIA, "connectors", "notifications"))
    _new_only_db = os.path.join(RIVIA, "connectors", "new_only", "example.db")
    os.makedirs(os.path.dirname(_new_only_db))
    _c = _sq.connect(_new_only_db)
    with _c:
        _c.execute("create table marks(x)")
        _c.execute("insert into marks values ('connector-only database')")
    _c.close()
    _hello_baks = [b for b in g.bak_items() if b[0] == "app-hello/hello.db.bak-20261210"]
    ok(_hello_baks == [("app-hello/hello.db.bak-20261210", "app-hello hello.db.bak-20261210",
                        _new_bak, False)],
       "the new connector folder supplies the .bak copy under the existing Ledger name")
    ok("app/hello/legacy" not in g._backup_names(), "an existing connector folder shadows the whole legacy folder")

    n_connector_up = len(fake.uploads)
    connector_run = g.run_drive_backup()
    connector_files = {f["db"]: f for f in connector_run["files"]}
    connector_hello = connector_files.get("app/hello/hello", {})
    ok(connector_run["ok"] is True and connector_hello.get("name") == "rivia-app-hello-hello.db"
       and connector_hello.get("drive_file_id") == hello_fid
       and b"new connector folder" in fake.files[hello_fid]["content"],
       "the new connector folder updates the same Drive file with its DB")
    connector_only = connector_files.get("app/new_only/example", {})
    ok(connector_only.get("name") == "rivia-app-new_only-example.db"
       and b"connector-only database" in fake.files[connector_only["drive_file_id"]]["content"],
       "a DB under connectors/ alone uploads with the existing rivia-app-<name>-<db>.db naming")
    check_private_notifications(connector_run, n_connector_up, "connector incremental backup")
    n_connector_force = len(fake.uploads)
    connector_force = g.run_drive_backup(force=True)
    ok(connector_force["ok"] is True and "app/new_only/example" in {f["db"] for f in connector_force["files"]},
       "forced backup uploads the connector-only DB")
    check_private_notifications(connector_force, n_connector_force, "connector forced backup")

    # ── adaptive memory: .adaptive/state.sqlite and .adaptive/mask.sqlite ──
    import shutil
    import stat
    import rivia_toggles as _toggles

    def _read_sqlite_rows(raw_bytes, query):
        snap_fd, snap_path = tempfile.mkstemp(prefix="rivia-check-", suffix=".db", dir=TMP)
        os.close(snap_fd)
        try:
            with open(snap_path, "wb") as fh:
                fh.write(raw_bytes)
            c = _sq.connect(snap_path)
            try:
                return c.execute(query).fetchall()
            finally:
                c.close()
        finally:
            if os.path.exists(snap_path):
                os.remove(snap_path)

    def _check_private_excluded(uploads_slice, label):
        names = [u["name"] for u in uploads_slice]
        ok(not any("today" in n.lower() or "dream" in n.lower() or "lines.db" in n.lower()
                   or any(db in n.lower() for db in SENSING_DBS) for n in names),
           "%s: today.db, dream_archive, context/ and notifications/lines.db never uploaded (%s)" % (label, names))
        ok(not any(b"private words" in fake.files[u["id"]]["content"] for u in uploads_slice),
           "%s: private day-log bytes never uploaded" % label)

    _ad_dir = os.path.join(RIVIA, ".adaptive")
    _ad_state = os.path.join(_ad_dir, "state.sqlite")
    _ad_mask = os.path.join(_ad_dir, "mask.sqlite")

    # Missing .adaptive folder + top-level ~/rivia/adaptive.db and adaptive-mask.db must not collide.
    ok(not os.path.exists(_ad_dir) and g._open_part_db("adaptive") is None and g._open_part_db("adaptive-mask") is None,
       "missing .adaptive folder is skipped quietly by _open_part_db")
    ok(g._db_path("adaptive") == _ad_state and g._db_path("adaptive-mask") == _ad_mask,
       "_db_path maps adaptive and adaptive-mask to .adaptive/state.sqlite and .adaptive/mask.sqlite")
    ok(g._drive_name("adaptive") == "rivia-adaptive.db"
       and g._drive_name("adaptive-mask") == "rivia-adaptive-mask.db",
       "_drive_name maps adaptive parts to rivia-adaptive.db and rivia-adaptive-mask.db")
    _top_ad = os.path.join(RIVIA, "adaptive.db")
    _top_mask = os.path.join(RIVIA, "adaptive-mask.db")
    for _p, _tag in ((_top_ad, "top-level-adaptive"), (_top_mask, "top-level-mask")):
        _c = _sq.connect(_p)
        _c.execute("create table decoy(v text)")
        _c.execute("insert into decoy values (?)", (_tag,))
        _c.commit()
        _c.close()
    _top_names = g._top_backup_names()
    ok(_top_names.count("adaptive") == 1 and _top_names.count("adaptive-mask") == 1,
       "top-level adaptive.db / adaptive-mask.db do not duplicate adaptive parts in _top_backup_names")
    _n_ad0 = len(fake.uploads)
    _ad_missing = g.run_drive_backup()
    ok(_ad_missing["ok"] is True and _ad_missing["uploaded"] is False and len(fake.uploads) == _n_ad0,
       "missing .adaptive folder skips adaptive parts and ignores top-level adaptive.db / adaptive-mask.db")
    ok(not os.path.exists(_ad_dir), "missing .adaptive folder is never created by backup")

    # Both files uploaded with right names and content, even while l9.adaptive switch is OFF
    # and while top-level adaptive.db / adaptive-mask.db are still on disk.
    ok(_toggles.runs("l9.adaptive") is False, "l9.adaptive is off by default during adaptive backup test")
    os.makedirs(_ad_dir, mode=0o700)
    _c = _sq.connect(_ad_state)
    _c.execute("create table facts(topic text, value text)")
    _c.execute("create table fact_terms(term text, topic text, primary key(term, topic)) without rowid")
    _c.execute("insert into facts values ('tea', 'oolong')")
    _c.execute("insert into fact_terms values ('oolong', 'tea')")
    _c.commit()
    _c.close()
    os.chmod(_ad_state, 0o600)
    _c = _sq.connect(_ad_mask)
    _c.execute("create table masks(id text primary key) without rowid")
    _c.execute("insert into masks values ('mask-v1')")
    _c.commit()
    _c.close()
    os.chmod(_ad_mask, 0o600)

    _ad_state_before = open(_ad_state, "rb").read()
    _ad_mask_before = open(_ad_mask, "rb").read()
    _n_ad1 = len(fake.uploads)
    _ad_first = g.run_drive_backup()
    ok(_ad_first["ok"] is True and _ad_first["uploaded"] is True,
       "adaptive backup uploads when .adaptive stores exist (even with l9.adaptive off)")
    _ad_by_db = {f["db"]: f for f in _ad_first["files"]}
    ok(set(_ad_by_db) == {"adaptive", "adaptive-mask"},
       "only adaptive and adaptive-mask upload: %s" % sorted(_ad_by_db))
    ok(_ad_by_db["adaptive"]["name"] == "rivia-adaptive.db"
       and _ad_by_db["adaptive-mask"]["name"] == "rivia-adaptive-mask.db",
       "adaptive stores use Drive names rivia-adaptive.db and rivia-adaptive-mask.db")
    _ad_fid = _ad_by_db["adaptive"]["drive_file_id"]
    _mask_fid = _ad_by_db["adaptive-mask"]["drive_file_id"]
    ok(fake.files[_ad_fid]["parents"] == [live_id] and fake.files[_mask_fid]["parents"] == [live_id],
       "adaptive stores upload into the Live folder")
    ok(_read_sqlite_rows(fake.files[_ad_fid]["content"], "select topic, value from facts") == [("tea", "oolong")]
       and b"top-level-adaptive" not in fake.files[_ad_fid]["content"],
       "rivia-adaptive.db has .adaptive/state.sqlite content, not top-level adaptive.db")
    ok(_read_sqlite_rows(fake.files[_mask_fid]["content"], "select id from masks") == [("mask-v1",)]
       and b"top-level-mask" not in fake.files[_mask_fid]["content"],
       "rivia-adaptive-mask.db has .adaptive/mask.sqlite content, not top-level adaptive-mask.db")
    ok(open(_ad_state, "rb").read() == _ad_state_before and open(_ad_mask, "rb").read() == _ad_mask_before,
       "adaptive stores are opened read-only and unchanged on disk")
    ok(stat.S_IMODE(os.stat(os.path.join(RIVIA, "backup", "adaptive.db")).st_mode) == 0o600
       and stat.S_IMODE(os.stat(os.path.join(RIVIA, "backup", "adaptive-mask.db")).st_mode) == 0o600,
       "adaptive local snapshots have mode 600")
    _check_private_excluded(fake.uploads[_n_ad1:], "adaptive first backup")
    os.remove(_top_ad)
    os.remove(_top_mask)

    # Unchanged on a second run = no new upload.
    _n_ad2 = len(fake.uploads)
    _ad_quiet = g.run_drive_backup()
    ok(_ad_quiet["ok"] is True and _ad_quiet["uploaded"] is False and len(fake.uploads) == _n_ad2,
       "unchanged adaptive stores trigger no second upload")

    # Changed state.sqlite = PATCH same file id, old version to History Ledger; mask untouched.
    _c = _sq.connect(_ad_state)
    _c.execute("insert into facts values ('mug', 'ceramic')")
    _c.commit()
    _c.close()
    _n_ad_cp = len(fake.copies)
    _n_ad_up = len(fake.uploads)
    _ad_chg = g.run_drive_backup()
    ok(_ad_chg["ok"] is True and _ad_chg["uploaded"] is True
       and [f["db"] for f in _ad_chg["files"]] == ["adaptive"]
       and _ad_chg["files"][0]["drive_file_id"] == _ad_fid
       and fake.uploads[-1]["method"] == "PATCH",
       "changed state.sqlite updates rivia-adaptive.db via PATCH without touching mask")
    ok(len(fake.copies) == _n_ad_cp + 1 and fake.copies[-1]["from"] == _ad_fid
       and fake.copies[-1]["parents"] == [ledger_id]
       and fake.copies[-1]["name"].startswith("rivia-adaptive.db (")
       and [l["kind"] for l in _ad_chg["ledger"]] == ["previous version"],
       "previous rivia-adaptive.db goes to the History Ledger before PATCH")
    ok(("mug", "ceramic") in _read_sqlite_rows(fake.files[_ad_fid]["content"], "select topic, value from facts"),
       "updated rivia-adaptive.db carries the new row")
    _check_private_excluded(fake.uploads[_n_ad_up:], "adaptive state change")

    # Changed mask.sqlite = PATCH same file id, old version to History Ledger; state untouched.
    _c = _sq.connect(_ad_mask)
    _c.execute("insert into masks values ('mask-v2')")
    _c.commit()
    _c.close()
    _n_mk_cp = len(fake.copies)
    _n_mk_up = len(fake.uploads)
    _mk_chg = g.run_drive_backup()
    ok(_mk_chg["ok"] is True and _mk_chg["uploaded"] is True
       and [f["db"] for f in _mk_chg["files"]] == ["adaptive-mask"]
       and _mk_chg["files"][0]["drive_file_id"] == _mask_fid
       and fake.uploads[-1]["method"] == "PATCH",
       "changed mask.sqlite updates rivia-adaptive-mask.db via PATCH without touching state")
    ok(len(fake.copies) == _n_mk_cp + 1 and fake.copies[-1]["from"] == _mask_fid
       and fake.copies[-1]["parents"] == [ledger_id]
       and fake.copies[-1]["name"].startswith("rivia-adaptive-mask.db ("),
       "previous rivia-adaptive-mask.db goes to the History Ledger before PATCH")
    ok(sorted(r[0] for r in _read_sqlite_rows(fake.files[_mask_fid]["content"], "select id from masks"))
       == ["mask-v1", "mask-v2"],
       "updated rivia-adaptive-mask.db carries both mask entries")
    _check_private_excluded(fake.uploads[_n_mk_up:], "adaptive mask change")

    # Missing single file (mask.sqlite absent): skipped quietly, never created; state still backs up.
    os.remove(_ad_mask)
    _c = _sq.connect(_ad_state)
    _c.execute("insert into facts values ('lamp', 'warm')")
    _c.commit()
    _c.close()
    _one_missing = g.run_drive_backup()
    ok(_one_missing["ok"] is True and [f["db"] for f in _one_missing["files"]] == ["adaptive"]
       and not os.path.exists(_ad_mask),
       "missing mask.sqlite is skipped quietly and never created while state.sqlite still backs up")

    # Symlink file (.adaptive/state.sqlite -> today.db): refused and skipped; mask.sqlite and core.db still back up.
    _c = _sq.connect(_ad_mask)
    _c.execute("create table masks(id text primary key) without rowid")
    _c.execute("insert into masks values ('mask-v3')")
    _c.commit()
    _c.close()
    os.chmod(_ad_mask, 0o600)
    os.remove(_ad_state)
    os.symlink(_today_db, _ad_state)
    touch_db("core", 201)
    _n_sym_file = len(fake.uploads)
    ok(g._open_part_db("adaptive") is None, "_open_part_db refuses symlinked state.sqlite")
    _sym_file_run = g.run_drive_backup()
    _sym_file_dbs = {f["db"] for f in _sym_file_run["files"]}
    ok(_sym_file_run["ok"] is True and "adaptive" not in _sym_file_dbs
       and {"adaptive-mask", "core"} <= _sym_file_dbs,
       "symlinked state.sqlite is skipped while adaptive-mask and core.db still back up: %s" % sorted(_sym_file_dbs))
    _check_private_excluded(fake.uploads[_n_sym_file:], "symlinked state.sqlite")

    # Symlinked mask.sqlite is also refused and skipped while core.db still backs up.
    os.unlink(_ad_state)
    os.remove(_ad_mask)
    os.symlink(_today_db, _ad_mask)
    touch_db("core", 202)
    _n_sym_mask = len(fake.uploads)
    ok(g._open_part_db("adaptive-mask") is None, "_open_part_db refuses symlinked mask.sqlite")
    _sym_mask_run = g.run_drive_backup()
    _sym_mask_dbs = {f["db"] for f in _sym_mask_run["files"]}
    ok(_sym_mask_run["ok"] is True and "adaptive-mask" not in _sym_mask_dbs and "core" in _sym_mask_dbs,
       "symlinked mask.sqlite is skipped while core.db still backs up: %s" % sorted(_sym_mask_dbs))
    _check_private_excluded(fake.uploads[_n_sym_mask:], "symlinked mask.sqlite")
    os.unlink(_ad_mask)

    # Hardlink file (.adaptive/state.sqlite hardlinked to today.db): refused and skipped when platform supports link().
    _linked = False
    if hasattr(os, "link"):
        try:
            os.link(_today_db, _ad_state)
            _linked = True
        except (AttributeError, OSError):
            _linked = False
    if _linked:
        touch_db("core", 205)
        _n_hl = len(fake.uploads)
        ok(g._open_part_db("adaptive") is None, "_open_part_db refuses hardlinked state.sqlite")
        _hl_run = g.run_drive_backup()
        _hl_dbs = {f["db"] for f in _hl_run["files"]}
        ok(_hl_run["ok"] is True and "adaptive" not in _hl_dbs and "core" in _hl_dbs,
           "hardlinked state.sqlite is skipped while core.db still backs up: %s" % sorted(_hl_dbs))
        _check_private_excluded(fake.uploads[_n_hl:], "hardlinked state.sqlite")
        os.unlink(_ad_state)

    # Symlinked .adaptive folder: both adaptive parts refused and skipped; core.db still backs up.
    _real_ad_target = os.path.join(TMP, "adaptive-symlink-target")
    os.makedirs(_real_ad_target, mode=0o700)
    _c = _sq.connect(os.path.join(_real_ad_target, "state.sqlite"))
    _c.execute("create table facts(topic text, value text)")
    _c.execute("insert into facts values ('secret', 'via-symlink')")
    _c.commit()
    _c.close()
    _c = _sq.connect(os.path.join(_real_ad_target, "mask.sqlite"))
    _c.execute("create table masks(id text primary key) without rowid")
    _c.execute("insert into masks values ('via-symlink')")
    _c.commit()
    _c.close()
    shutil.rmtree(_ad_dir)
    os.symlink(_real_ad_target, _ad_dir)
    touch_db("core", 203)
    _n_sym_dir = len(fake.uploads)
    ok(g._open_part_db("adaptive") is None and g._open_part_db("adaptive-mask") is None,
       "_open_part_db refuses symlinked .adaptive folder")
    _sym_dir_run = g.run_drive_backup()
    _sym_dir_dbs = {f["db"] for f in _sym_dir_run["files"]}
    ok(_sym_dir_run["ok"] is True and "adaptive" not in _sym_dir_dbs and "adaptive-mask" not in _sym_dir_dbs
       and "core" in _sym_dir_dbs,
       "symlinked .adaptive folder skips both adaptive parts while core.db still backs up: %s" % sorted(_sym_dir_dbs))
    _check_private_excluded(fake.uploads[_n_sym_dir:], "symlinked .adaptive folder")

    # Remove symlink so folder is missing again: skipped quietly, never recreated.
    os.unlink(_ad_dir)
    touch_db("core", 204)
    _n_gone = len(fake.uploads)
    _gone_run = g.run_drive_backup()
    ok(_gone_run["ok"] is True and [f["db"] for f in _gone_run["files"]] == ["core"]
       and not os.path.exists(_ad_dir),
       "removed .adaptive folder is skipped quietly and not recreated while core.db still backs up")
    _check_private_excluded(fake.uploads[_n_gone:], "removed .adaptive folder")

    # Restore text names both adaptive files, paths, and permissions (chmod 700 / chmod 600).
    _ad_restore = g.restore_text()
    ok("rivia-adaptive.db" in _ad_restore and "rivia-adaptive-mask.db" in _ad_restore,
       "restore_text() names rivia-adaptive.db and rivia-adaptive-mask.db")
    ok("~/rivia/.adaptive/state.sqlite" in _ad_restore and "~/rivia/.adaptive/mask.sqlite" in _ad_restore
       and "folder chmod 700, files chmod 600" in _ad_restore,
       "restore_text() gives both adaptive restore paths and chmod 700 / chmod 600")
finally:
    g.RETIRED_APPS = _orig_retired_apps

# User-built plugins use the same top-level SQLite snapshot and Drive file as other parts.
touch_db("plugins", "Garden plan")
plugin_backup = g.run_drive_backup(only=("plugins",))
ok(plugin_backup["ok"] is True and [f["name"] for f in plugin_backup["files"]] == ["rivia-plugins.db"],
   "plugins.db is uploaded to its own Drive file")
with _sq.connect(os.path.join(RIVIA, "backup", "plugins.db")) as plugin_snapshot:
    ok(plugin_snapshot.execute("select x from test_rows").fetchone() == ("Garden plan",),
       "the local plugins.db snapshot retains the stored content")
ok("rivia-plugins.db" in g.restore_text(), "RESTORE.md lists the plugins database")

# rivia.sh routes the command
sh = open(_paths.rivia_sh()).read()
ok("backup) sched_gcal" in sh, "rivia.sh has rivia sched backup")

# Did not touch the box home database
ok(os.path.abspath(g._store().rivia_dir()).startswith(os.path.abspath(TMP)),
   "the test database lives under the throwaway folder, not ~/rivia")
ok(os.path.abspath(g.token_path()).startswith(os.path.abspath(TMP)),
   "the test token lives under the throwaway folder, not ~/.rivia")

httpd.shutdown()
print("\nDRIVE BACKUP PASS")
