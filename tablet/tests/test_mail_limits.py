"""T295: what Rivia may ever change in Jordan's Gmail, and who may.

One thing only: put ONE of his own labels on emails and take them out of the inbox. Never trash, delete, spam, send,
drafts, filters or labels of Gmail's own; no tool of hers and no connector code can do it; and Google is asked for the
permission only once he has switched one of the two mail routines on.
Fake Google and a throwaway home; never touches ~/rivia, ~/.rivia or the network.
    python test_mail_limits.py
"""
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(
    HOME=TMP, RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=DOT, RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"), RIVIA_CONNECTORS="1", RIVIA_TRUST_KILL="0",
    RIVIA_GOOGLE_CLIENT_ID="client-made-up", RIVIA_GOOGLE_CLIENT_SECRET="csecret-made-up",
)
for k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR", "RIVIA_ROUTINES_DIR"):
    os.environ.pop(k, None)
import _paths  # noqa: E402  tests/_paths.py: where the code is

_paths.add_code_to_path()

import rivia_appkit as kit  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_google as google  # noqa: E402
import rivia_toggles as toggles  # noqa: E402

CHECKS = 0


def ok(cond, label):
    global CHECKS
    CHECKS += 1
    assert cond, label
    print("  ok ·", label)


READ = "https://www.googleapis.com/auth/gmail.readonly"
CHANGE = "https://www.googleapis.com/auth/gmail.modify"
API = "https://www.googleapis.com/gmail/v1/users/me/"
MOVE = API + "messages/batchModify"
GOOD = {"ids": ["18c0ffee00000001", "18c0ffee00000002"], "addLabelIds": ["Label_12"], "removeLabelIds": ["INBOX"]}
SENT = []


def fake_google(method, url, headers, data, connect_timeout=None, read_timeout=None):
    SENT.append((method, url, json.loads(data) if data else None))
    return 204, {}, b""


google.CONNECTOR_HTTP = fake_google


def token(*scopes):
    google.save_tokens({"refresh_token": "made-up-" + secrets.token_hex(4), "access_token": "made-up-" + secrets.token_hex(8),
                        "expiry": time.time() + 3000, "token_type": "Bearer",
                        "scope": " ".join((*google.REQUIRED_SCOPES, *scopes))})


def switches(**on):
    """Jordan's saved switches, written the way his app's button does: connector_gmail=True, routine_blocked_mail=True."""
    os.makedirs(os.path.dirname(toggles.path()), exist_ok=True)
    with open(toggles.path(), "w") as f:
        json.dump({"version": toggles.VERSION, "choices": {k.replace("_", ".", 1): v for k, v in on.items()}}, f)


def call(method="POST", url=MOVE, body=GOOD, *, door=True, kind="acts", connector="gmail", params=None, scope=CHANGE):
    """One request the way the mail job makes it. Returns (status, code, how many requests went out)."""
    before = len(SENT)
    c, k = connectors._CURRENT_CONNECTOR.set(connector), connectors._CURRENT_KIND.set(kind)
    try:
        if door:
            with google.gmail_change_open():
                status, rep = kit.google_request(connector, method, url, params=params, body=body, scopes=[scope])
        else:
            status, rep = kit.google_request(connector, method, url, params=params, body=body, scopes=[scope])
    finally:
        connectors._CURRENT_KIND.reset(k)
        connectors._CURRENT_CONNECTOR.reset(c)
    return status, (rep or {}).get("code") if isinstance(rep, dict) or rep is None else None, len(SENT) - before


connectors.load_all()
token(READ, CHANGE)
ok(connectors.is_loaded("gmail") and CHANGE in connectors.connector_google_scopes("gmail"), "the Gmail connector declares the permission")

print("1. The one thing that is allowed")
status, code, n = call()
ok(status == 204 and code is None and n == 1 and SENT[-1] == ("POST", MOVE, GOOD), "his label on, out of the inbox: goes through as it is")
ok(call(body={**GOOD, "removeLabelIds": []})[2] == 1, "his label on, stays in the inbox: goes through")
ok(call(body={**GOOD, "ids": ["18c0ffee%08x" % i for i in range(100)]})[2] == 1, "a hundred emails in one call")

print("2. Everything else in his Gmail is refused before the network")
for what, method, path in (
        ("trash", "POST", "messages/18c0ffee00000001/trash"), ("untrash", "POST", "messages/18c0ffee00000001/untrash"),
        ("delete", "DELETE", "messages/18c0ffee00000001"), ("delete many", "POST", "messages/batchDelete"),
        ("send", "POST", "messages/send"), ("insert", "POST", "messages"), ("import", "POST", "messages/import"),
        ("change one", "POST", "messages/18c0ffee00000001/modify"), ("a whole thread", "POST", "threads/18c0ffee00000001/modify"),
        ("trash a thread", "POST", "threads/18c0ffee00000001/trash"), ("a draft", "POST", "drafts"), ("send a draft", "POST", "drafts/send"),
        ("a new label", "POST", "labels"), ("rename a label", "PATCH", "labels/Label_12"), ("delete a label", "DELETE", "labels/Label_12"),
        ("a filter", "POST", "settings/filters"), ("forwarding", "PUT", "settings/autoForwarding"), ("an out-of-office", "PUT", "settings/vacation"),
        ("the right address, wrong method", "PUT", "messages/batchModify"), ("the right address with something behind it", "POST", "messages/batchModify/x"),
        ("the right address with a query", "POST", "messages/batchModify?alt=json")):
    ok(call(method, API + path)[2] == 0, "%s: refused" % what)
ok(call(params={"alt": "json"})[2] == 0, "parameters on the label call: refused")
ok(call(url="https://www.googleapis.com/gmail/v1/users/someone/messages/batchModify")[2] == 0, "another mailbox: refused")
ok(call(url="https://gmail.googleapis.com/gmail/v1/users/me/messages/batchModify")[2] == 0, "another host: refused")

print("3. The label call itself: only one own label, only out of the inbox")
for what, body in (
        ("no body", None), ("a list", [GOOD]), ("nothing in it", {}), ("something extra", {**GOOD, "trash": True}),
        ("no emails", {**GOOD, "ids": []}), ("101 emails", {**GOOD, "ids": ["18c0ffee%08x" % i for i in range(101)]}),
        ("the same email twice", {**GOOD, "ids": ["18c0ffee00000001"] * 2}), ("an odd id", {**GOOD, "ids": ["../trash"]}),
        ("a number as id", {**GOOD, "ids": [18]}), ("no label", {**GOOD, "addLabelIds": []}),
        ("two labels", {**GOOD, "addLabelIds": ["Label_1", "Label_2"]}), ("a label with a blank", {**GOOD, "addLabelIds": ["Label_1 "]}),
        ("text instead of a list", {**GOOD, "addLabelIds": "Label_12"}), ("mark as read", {**GOOD, "removeLabelIds": ["UNREAD"]}),
        ("out of the inbox and read", {**GOOD, "removeLabelIds": ["INBOX", "UNREAD"]}), ("take an own label off", {**GOOD, "removeLabelIds": ["Label_3"]}),
        ("nothing said about the inbox", {k: v for k, v in GOOD.items() if k != "removeLabelIds"})):
    ok(call(body=body)[2] == 0, "%s: refused" % what)
for label in ("TRASH", "SPAM", "INBOX", "SENT", "DRAFT", "UNREAD", "STARRED", "IMPORTANT", "CATEGORY_PROMOTIONS", "label_12", "Label_"):
    ok(call(body={**GOOD, "addLabelIds": [label]})[2] == 0, "Gmail's own label %s: refused" % label)

print("4. Who may: only the mail job, only while it opens the door")
ok(call(door=False)[1] == "bad_method" and call(door=False)[2] == 0, "the door is closed: refused, though everything else is right")
ok(call(kind="reads")[2] == 0, "a reading tool: refused, even with the door open")
ok(call(connector="calendar")[2] == 0, "another connector: refused, even with the door open")
# A connector of its own making that declares the permission itself: his Gmail isn't its business, whatever it asks for.
real_scopes = connectors.connector_google_scopes
connectors.connector_google_scopes = lambda name: [CHANGE, READ] if name == "stranger" else real_scopes(name)
for path in ("messages/send", "messages/batchModify", "messages/batchDelete", "messages/18c0ffee00000001/trash", "messages"):
    for door in (False, True):
        ok(call(url=API + path, connector="stranger", door=door)[2] == 0, "a connector called stranger, %s, door %s: refused" % (path, "open" if door else "closed"))
ok(call("GET", API + "messages", body=None, connector="stranger", scope=READ)[2] == 0, "it can't read his mail either")
ok(call(url="https://www.googleapis.com/%67mail/v1/users/me/messages/send", connector="stranger")[2] == 0, "nor with a disguised address")
connectors.connector_google_scopes = real_scopes
try:
    with google.gmail_change_open():
        raise RuntimeError("made up")
except RuntimeError:
    pass
ok(call(door=False)[2] == 0, "an error closes the door again")
seen = []
with google.gmail_change_open():
    t = threading.Thread(target=lambda: seen.append(call(door=False)[2]))
    t.start()
    t.join()
ok(seen == [0], "a tool running at the same moment finds it closed")
users = {}
for path in _paths.code_files():
    text = open(path, encoding="utf-8").read().replace("SCOPE_GMAIL_CHANGE", "SCOPE_OF_IT")
    for word in ("gmail_change_open", "_GMAIL_CHANGE", "batchModify", "gmail.modify", "SCOPE_OF_IT"):
        if word in text:
            users.setdefault(word, set()).add(os.path.basename(path))
ok(users["gmail_change_open"] <= {"rivia_google.py", "rivia_mail_sort.py"} and users["_GMAIL_CHANGE"] == {"rivia_google.py"},
   "nobody else in the code opens the door: %s" % sorted(users["gmail_change_open"]))
ok(users["batchModify"] | users["gmail.modify"] | users["SCOPE_OF_IT"] <= {"rivia_google.py", "rivia_mail_sort.py"}, "or knows the call or the permission")
connectors_dir = connectors.connectors_dir()
holders = {f for root, _d, files in os.walk(connectors_dir) for f in files if f.endswith((".py", ".json"))
           and os.sep + "tests" not in root and "gmail_change_open" in open(os.path.join(root, f), encoding="utf-8").read()}
ok(holders == set(), "no connector mentions the door")
manifest = json.load(open(os.path.join(connectors_dir, "gmail", "manifest.json")))
ok(all(tool["kind"] == "reads" and CHANGE not in tool.get("needs_scopes", []) for tool in manifest["tools"]),
   "every Gmail tool of hers only reads and none asks for the new permission")
token(READ)
ok(call()[1] == "needs_google_permission" and call()[2] == 0, "without his permission nothing is sent")

print("5. The permission is asked for only once a mail routine is on")


def asked():
    n = google.needed_permissions()
    return CHANGE in n["needed"], n["checked"]


connectors._cleanup_all_connectors()    # as in a separate process: the switches come from his file
import rivia_routines as routines  # noqa: E402
routines._cleanup_all_routines()
ok(not [p for p in toggles.BY_ID if p.startswith(("connector.", "routine."))], "no switch is registered here")
switches(connector_gmail=True)
ok(asked() == (False, True), "Gmail on, both routines off: not asked")
ok([g["scopes"] for g in google.missing_permissions_for({*google.REQUIRED_SCOPES, READ})] == [], "and nothing is reported missing")
switches(connector_gmail=True, routine_blocked_mail=True)
ok(asked() == (True, True), "blocked senders on: asked")
ok(google.missing_permissions_for({*google.REQUIRED_SCOPES, READ})[0]["connector"] == "gmail", "under the name Gmail")
switches(connector_gmail=True, routine_tech_news=True)
ok(asked() == (True, True), "tech news on: asked")
switches(connector_gmail=False, routine_blocked_mail=True)
ok(asked() == (False, True), "Gmail itself off: not asked")
switches(connector_gmail=True, routine_blocked_mail=False, routine_tech_news=False)
ok(asked() == (False, True), "both off again: not asked any more")
switches(connector_gmail=True)
connectors.load_all()
card = next(c for c in connectors.screen_view()["connectors"] if c["name"] == "gmail")
ok(card["google"] == {"needs": [READ], "missing": []}, "the app's Gmail card doesn't ask for it either: %r" % card["google"])
ok(not re.search(r"never (?:moves|labels)|[Rr]ead-only", card["description"]) and "Never sends, replies or deletes" in card["description"],
   "and its text says what is true")
print("%d checks passed" % CHECKS)
sys.exit(0)
