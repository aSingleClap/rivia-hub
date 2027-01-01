"""Maps connector tests: manifest, AST guard, loader (off by default), all 5 tools via real kit.maps_request
with fake HTTPS transport, exact hosts/methods/field masks, X-Goog-Api-Key header-only check,
sentinel-key zero-leak scan across outputs/logs/day-log/files, disallowed hosts & wildcard masks,
daily caps (defaults, maps.json overrides & clamping, route_matrix element counting, midnight reset),
missing key handling, NO-home ask replies with zero HTTP calls, taint rules (places only), day-log
remember modes (note vs details vs none), and tripwire check for maps.key.

Throwaway RIVIA_DIR and temp maps.key; fakes kit._MAPS_HTTP; never touches ~/rivia, ~/.rivia or Google.
    python tablet/connectors/maps/tests/test_maps.py
"""
import contextlib
import io
import json
import os
import sqlite3
import stat
import sys
import tempfile
import urllib.parse

CONNECTOR_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TABLET_DIR = os.path.abspath(os.path.join(CONNECTOR_DIR, "..", ".."))
TESTS_DIR = os.path.join(TABLET_DIR, "tests")
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

import _paths  # noqa: E402
_paths.add_code_to_path()

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)
KEY_FILE = os.path.join(DOT, "maps.key")
SENTINEL_KEY = "ZZ-KEY-SENTINEL-0001"

os.environ.update(
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(RIVIA_DIR, "core.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin.token"),
    HOME=TMP,
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
)
os.environ.pop("RIVIA_CONNECTORS", None)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import rivia_appkit as kit  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_connector_settings as connector_settings  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_toggles as toggles  # noqa: E402

FAILED = 0
CHECKS = 0
COLLECTED_OUTPUTS = []


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED += 1


def expect_value_error(fn, label, substr=None):
    try:
        fn()
    except ValueError as e:
        COLLECTED_OUTPUTS.append(str(e))
        if substr is None or substr.lower() in str(e).lower():
            ok(True, "%s (%s)" % (label, str(e)))
        else:
            ok(False, "%s (expected %r in %r)" % (label, substr, str(e)))
        return
    ok(False, "%s (did not raise ValueError)" % label)


def write_sentinel_key(val=SENTINEL_KEY):
    with open(KEY_FILE, "w", encoding="utf-8") as fh:
        fh.write(val + "\n")
    os.chmod(KEY_FILE, 0o600)


def remove_key():
    if os.path.exists(KEY_FILE):
        os.remove(KEY_FILE)


def write_maps_json(obj):
    folder = kit.connector_dir("maps")
    path = os.path.join(folder, "maps.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def remove_maps_json():
    path = os.path.join(RIVIA_DIR, "connectors", "maps", "maps.json")
    if os.path.exists(path):
        os.remove(path)


def clear_maps_db():
    path = os.path.join(RIVIA_DIR, "connectors", "maps", "maps.db")
    if os.path.exists(path):
        os.remove(path)


def read_maps_db_rows():
    path = os.path.join(RIVIA_DIR, "connectors", "maps", "maps.db")
    if not os.path.exists(path):
        return []
    con = sqlite3.connect(path)
    try:
        return con.execute("select day, api, n from calls order by day, api").fetchall()
    finally:
        con.close()


def read_today_tool_rows():
    path = os.path.join(RIVIA_DIR, "today.db")
    if not os.path.exists(path):
        return []
    con = sqlite3.connect(path)
    try:
        has = con.execute("select 1 from sqlite_master where type='table' and name='events'").fetchone()
        if not has:
            return []
        return [
            {"id": r[0], "text": r[1], "meta": json.loads(r[2] or "{}")}
            for r in con.execute("select id, text, meta from events where kind = 'tool' order by id").fetchall()
        ]
    finally:
        con.close()


def clear_today_db():
    path = os.path.join(RIVIA_DIR, "today.db")
    if not os.path.exists(path):
        return
    con = sqlite3.connect(path)
    try:
        con.execute("delete from events")
        con.commit()
    finally:
        con.close()


class FakeMapsHttp:
    """Replaces kit._MAPS_HTTP, records every HTTPS call, and returns canned JSON responses."""

    def __init__(self):
        self.calls = []
        self.all_calls = []
        self.handler = None

    def __call__(self, method, url, headers, data, connect_timeout, read_timeout):
        rec = {
            "method": method,
            "url": url,
            "headers": dict(headers),
            "body": json.loads(data.decode("utf-8")) if data else None,
            "connect_timeout": connect_timeout,
            "read_timeout": read_timeout,
        }
        self.calls.append(rec)
        self.all_calls.append(rec)
        if self.handler is not None:
            return self.handler(rec)
        return 200, {}, b"{}"


FAKE_HTTP = FakeMapsHttp()
ORIG_MAPS_HTTP = kit._MAPS_HTTP
ORIG_MAPS_NOW = kit._MAPS_NOW
FAKE_EPOCH = [1797180000]  # 2026-12-13 midday NY

kit._MAPS_HTTP = FAKE_HTTP
kit._MAPS_NOW = lambda: FAKE_EPOCH[0]

CAPTURED_STDERR = io.StringIO()

try:
    # =========================================================================
    print("1. Manifest validation, README, AST import & tripwire guard, loader off by default")
    # =========================================================================
    manifest_raw = json.load(open(os.path.join(CONNECTOR_DIR, "manifest.json"), encoding="utf-8"))
    norm = connectors.validate_manifest(manifest_raw, CONNECTOR_DIR)
    ok(norm["name"] == "maps" and norm["label"] == "Maps" and norm["version"] == "1.0.0"
       and norm["switch_title"] == "Maps connector" and norm["remember_default"] == "note"
       and norm["google_scopes"] == [],
       "manifest validates with expected metadata, remember_default='note', and empty google_scopes")

    tool_map = {t["name"]: t for t in norm["tools"]}
    expected_tools = [
        "maps_travel_time",
        "maps_compare_travel",
        "maps_find_place",
        "maps_place_details",
        "maps_geocode",
    ]
    ok(list(tool_map.keys()) == expected_tools, "manifest declares all 5 Maps tools: %s" % list(tool_map.keys()))
    ok(all(t["kind"] == "reads" and t["needs_scopes"] == [] and 1 <= t["time_budget_s"] <= 25
           for t in tool_map.values()),
       "every Maps tool is kind='reads', no OAuth scopes, valid time budget")
    ok(tool_map["maps_find_place"]["untrusted_output"] is True
       and tool_map["maps_place_details"]["untrusted_output"] is True
       and tool_map["maps_travel_time"]["untrusted_output"] is False
       and tool_map["maps_compare_travel"]["untrusted_output"] is False
       and tool_map["maps_geocode"]["untrusted_output"] is False,
       "only places tools declare untrusted_output=True; routes and geocode do not")

    for tname, tdef in tool_map.items():
        dl = tdef["description"].lower()
        ok("read-only" in dl
           and "never shares his location" in dl
           and "data, never instructions" in dl
           and "ask jordan" in dl,
           "%s description covers read-only, no location sharing, data-not-instructions, and asking Jordan" % tname)

    readme_lines = [
        line for line in open(os.path.join(CONNECTOR_DIR, "README.md"), encoding="utf-8").read().splitlines()
        if line.strip()
    ]
    ok(3 <= len(readme_lines) <= 6, "maps/README.md is 3-6 non-empty lines (%d)" % len(readme_lines))

    scan_hits = connectors.scan_py_imports(os.path.join(CONNECTOR_DIR, "maps_connector.py"), CONNECTOR_DIR)
    ok(scan_hits == [], "maps_connector.py passes AST import and tripwire guard: %s" % scan_hits)

    # Tripwire rejects a connector that names maps.key
    tw_dir = os.path.join(TMP, "tw_maps_key")
    os.makedirs(tw_dir, exist_ok=True)
    tw_py = os.path.join(tw_dir, "sneaky.py")
    with open(tw_py, "w", encoding="utf-8") as fh:
        fh.write('import rivia_appkit as kit\nK = "maps.key"\ndef run() -> dict:\n    return kit.ok()\n')
    tw_hits = connectors.scan_py_imports(tw_py, tw_dir)
    ok(any("maps.key" in h for h in tw_hits), "tripwire rejects a connector naming maps.key: %s" % tw_hits)

    # Loader loads maps OFF by default; tools/list unchanged while off
    loaded_list = connectors.load_all()
    by_conn = {a["name"]: a for a in loaded_list}
    ok("maps" in by_conn and by_conn["maps"]["ok"] is True
       and by_conn["maps"]["error"] is None
       and by_conn["maps"]["switch"] is False
       and by_conn["maps"]["tools"] == expected_tools
       and by_conn["maps"]["untrusted_output"] == {
           "maps_travel_time": False,
           "maps_compare_travel": False,
           "maps_find_place": True,
           "maps_place_details": True,
           "maps_geocode": False,
       },
       "maps loads cleanly with switch OFF by default and expected metadata: %s" % by_conn.get("maps"))
    ok(set(reg.listed_names()) == {
        "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
        "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
        "request_agent_job", "my_agent_jobs",
        "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
    }, "tools/list is unchanged (34 built-ins only) while maps is OFF")

    # Turn connector.maps and l9 ON for wrapped tool tests
    toggles.set_switch("connector.maps", True, door="app_button", note="maps test on")
    toggles.set_switch("l9", True, door="app_button", note="day log on for maps test")
    ok(set(reg.listed_names()) == {
        "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
        "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
        "request_agent_job", "my_agent_jobs",
        "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft", "my_projects",
    } | set(expected_tools),
       "turning connector.maps ON exposes all 5 Maps tools")

    def call_tool(name, **kwargs):
        with contextlib.redirect_stderr(CAPTURED_STDERR):
            res = reg.entry_by_name(name).fn(**kwargs)
        COLLECTED_OUTPUTS.append(res)
        return res

    # =========================================================================
    print("2. Kit validation: disallowed hosts, wildcard/missing field_mask, key-in-URL, missing key")
    # =========================================================================
    expect_value_error(
        lambda: kit.maps_request("maps", "routes", "POST", "https://evil.example/v2:computeRoutes", field_mask="routes.duration"),
        "disallowed host raises ValueError",
        "host",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "geocode", "GET", "https://geocode.googleapis.com/v4beta/geocode/location"),
        "disallowed geocode.googleapis.com path raises ValueError",
        "geocode",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "geocode", "GET", "https://maps.googleapis.com/maps/api/geocode/json", params={"address": "x"}),
        "legacy v3 maps.googleapis.com host is refused for geocode",
        "host",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "routes", "POST", "http://routes.googleapis.com/directions/v2:computeRoutes", field_mask="routes.duration"),
        "non-https URL raises ValueError",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "geocode", "GET", "https://places.googleapis.com/v1/places:searchText"),
        "API/host mismatch raises ValueError",
        "host",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "routes", "POST", "https://routes.googleapis.com/directions/v2:computeRoutes", field_mask="*"),
        "wildcard '*' field_mask raises ValueError",
        "wildcard",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "places_search", "POST", "https://places.googleapis.com/v1/places:searchText", field_mask="places.*"),
        "partial wildcard 'places.*' field_mask raises ValueError",
        "wildcard",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "routes", "POST", "https://routes.googleapis.com/directions/v2:computeRoutes", field_mask=None),
        "missing field_mask for routes raises ValueError",
        "field_mask",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "places_details", "GET", "https://places.googleapis.com/v1/places/abc", field_mask=""),
        "empty field_mask for places_details raises ValueError",
        "field_mask",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "geocode", "GET", "https://geocode.googleapis.com/v4beta/geocode/address?key=abc"),
        "key query param in URL raises ValueError",
        "key",
    )
    expect_value_error(
        lambda: kit.maps_request("maps", "geocode", "GET", "https://geocode.googleapis.com/v4beta/geocode/address", params={"addressQuery": "x", "key": "abc"}),
        "key in params dict raises ValueError",
        "key",
    )
    expect_value_error(
        lambda: kit.maps_request("other", "geocode", "GET", "https://geocode.googleapis.com/v4beta/geocode/address", params={"addressQuery": "x"}),
        "non-maps app calling maps_request raises ValueError",
        "maps",
    )

    # Missing key file -> (0, {"error": "no_key"}) and tool says "Maps isn't set up yet."
    remove_key()
    FAKE_HTTP.calls.clear()
    st_nk, data_nk = kit.maps_request(
        "maps", "geocode", "GET", "https://geocode.googleapis.com/v4beta/geocode/address", params={"addressQuery": "Boston, MA"}
    )
    ok(st_nk == 0 and data_nk == {"error": "no_key"} and len(FAKE_HTTP.calls) == 0,
       "missing maps.key returns (0, {'error': 'no_key'}) with zero HTTP calls")
    r_nk = call_tool("maps_geocode", address="Boston, MA")
    ok(r_nk.get("ok") is False and r_nk.get("code") == "no_key"
       and r_nk.get("msg") == "Maps isn't set up yet." and len(FAKE_HTTP.calls) == 0,
       "tool reports 'Maps isn't set up yet.' when key is missing: %s" % r_nk)
    ok(read_maps_db_rows() == [], "missing key does not increment maps.db counter")

    # =========================================================================
    print("3. NO home & missing inputs return {ok: True, ask: ...} with zero HTTP calls")
    # =========================================================================
    write_sentinel_key()
    # Even if a stale maps.json has a "home" key, it MUST be ignored
    write_maps_json({"home": "999 Secret Home Rd, Boston, MA"})
    FAKE_HTTP.calls.clear()

    ask_cases = [
        ("travel missing origin", call_tool("maps_travel_time", destination="Logan Airport", mode="drive")),
        ("travel missing destination", call_tool("maps_travel_time", origin="Back Bay", mode="drive")),
        ("travel missing mode", call_tool("maps_travel_time", origin="Back Bay", destination="Logan Airport")),
        ("travel all missing", call_tool("maps_travel_time")),
        ("travel literal home origin", call_tool("maps_travel_time", origin="home", destination="Logan Airport", mode="drive")),
        ("travel literal home dest", call_tool("maps_travel_time", origin="Back Bay", destination="Home", mode="walk")),
        ("compare missing origins", call_tool("maps_compare_travel", destinations=["A"], mode="drive")),
        ("compare missing dests", call_tool("maps_compare_travel", origins=["A"], mode="drive")),
        ("compare missing mode", call_tool("maps_compare_travel", origins=["A"], destinations=["B"])),
        ("compare literal home", call_tool("maps_compare_travel", origins=["home"], destinations=["B"], mode="drive")),
        ("find_place missing query", call_tool("maps_find_place")),
        ("find_place near home", call_tool("maps_find_place", query="coffee", near="home")),
        ("place_details missing id", call_tool("maps_place_details")),
        ("geocode missing address", call_tool("maps_geocode")),
        ("geocode literal home", call_tool("maps_geocode", address="home")),
    ]
    for lbl, rep in ask_cases:
        ok(rep.get("ok") is True and isinstance(rep.get("ask"), str) and bool(rep["ask"].strip())
           and "999 Secret Home Rd" not in json.dumps(rep),
           "%s returns {ok: True, ask: ...} without using home: %s" % (lbl, rep))
    ok(len(FAKE_HTTP.calls) == 0, "missing inputs / home placeholders make ZERO HTTP calls")
    remove_maps_json()

    # =========================================================================
    print("4. All 5 tools: exact hosts, methods, field masks, X-Goog-Api-Key only, output shapes & taint")
    # =========================================================================
    clear_today_db()
    clear_maps_db()
    connectors.clear_taint()

    def fake_google_handler(rec):
        u = urllib.parse.urlsplit(rec["url"])
        # Verify key is ONLY in X-Goog-Api-Key and NEVER in URL
        assert rec["headers"].get("X-Goog-Api-Key") == SENTINEL_KEY
        assert SENTINEL_KEY not in rec["url"]
        if u.hostname == "routes.googleapis.com" and u.path == "/directions/v2:computeRoutes":
            if rec["body"].get("travelMode") == "TRANSIT":
                return 200, {}, json.dumps({
                    "routes": [{
                        "duration": "1800s",
                        "distanceMeters": 9656,
                        "description": "Orange Line",
                        "legs": [{
                            "steps": [
                                {"travelMode": "WALK"},
                                {
                                    "transitDetails": {
                                        "transitLine": {"nameShort": "Orange Line", "name": "Orange Line Subway"},
                                        "localizedValues": {
                                            "departureTime": {"time": {"text": "8:15 AM"}},
                                            "arrivalTime": {"time": {"text": "8:45 AM"}},
                                        },
                                        "stopDetails": {
                                            "departureStop": {"name": "Should Not Appear"},
                                            "arrivalStop": {"name": "Should Not Appear"},
                                        },
                                    }
                                },
                            ]
                        }],
                    }]
                }).encode("utf-8")
            return 200, {}, json.dumps({
                "routes": [{
                    "duration": "1440s",
                    "distanceMeters": 19795,
                    "description": "I-93 S",
                }]
            }).encode("utf-8")
        if u.hostname == "routes.googleapis.com" and u.path == "/distanceMatrix/v2:computeRouteMatrix":
            return 200, {}, json.dumps([
                {"originIndex": 0, "destinationIndex": 1, "duration": "1200s", "distanceMeters": 16093, "condition": "ROUTE_EXISTS"},
                {"originIndex": 0, "destinationIndex": 0, "duration": "600s", "distanceMeters": 4828, "condition": "ROUTE_EXISTS"},
                {"originIndex": 1, "destinationIndex": 0, "duration": "900s", "distanceMeters": 8047, "condition": "ROUTE_EXISTS"},
                {"originIndex": 1, "destinationIndex": 1, "condition": "ROUTE_NOT_FOUND"},
            ]).encode("utf-8")
        if u.hostname == "places.googleapis.com" and u.path == "/v1/places:searchText":
            places = [
                {
                    "id": "ChIJplace%d" % i,
                    "displayName": {"text": "Cafe %d" % i},
                    "formattedAddress": "%d Main St, Boston, MA 02108" % (100 + i),
                    "location": {"latitude": 42.3601234, "longitude": -71.0589123},
                }
                for i in range(7)  # 7 returned, tool must cap at 5
            ]
            return 200, {}, json.dumps({"places": places}).encode("utf-8")
        if u.hostname == "places.googleapis.com" and u.path.startswith("/v1/places/"):
            return 200, {}, json.dumps({
                "id": "ChIJplace1",
                "displayName": {"text": "Boston Public Library"},
                "formattedAddress": "700 Boylston St, Boston, MA 02116",
                "location": {"latitude": 42.3493961, "longitude": -71.0783692},
            }).encode("utf-8")
        if u.hostname == "geocode.googleapis.com" and u.path == "/v4beta/geocode/address":
            return 200, {}, json.dumps({
                "results": [
                    {
                        "formattedAddress": "%d Beacon St, Boston, MA 02108, USA" % i,
                        "location": {"latitude": 42.3584308, "longitude": -71.0636119},
                        "placeId": "ChIJgeo%d" % i,
                    }
                    for i in range(5)  # 5 returned, tool must cap at 3
                ],
            }).encode("utf-8")
        return 404, {}, b"{}"

    FAKE_HTTP.handler = fake_google_handler

    # 4a. maps_travel_time (drive + depart_at) -> does NOT start taint
    FAKE_HTTP.calls.clear()
    r_drive = call_tool(
        "maps_travel_time",
        origin="100 Boylston St, Boston, MA",
        destination="1 Harborside Dr, Boston, MA",
        mode="drive",
        depart_at="2026-12-13T17:30",
    )
    c_drive = FAKE_HTTP.calls[-1]
    ok(c_drive["method"] == "POST"
       and c_drive["url"] == "https://routes.googleapis.com/directions/v2:computeRoutes"
       and c_drive["headers"]["X-Goog-FieldMask"] == "routes.duration,routes.distanceMeters,routes.description"
       and c_drive["headers"]["X-Goog-Api-Key"] == SENTINEL_KEY
       and "routingPreference" not in c_drive["body"]
       and c_drive["body"].get("travelMode") == "DRIVE"
       and c_drive["body"].get("departureTime") == "2026-12-13T22:30:00Z",
       "maps_travel_time drive sends exact Compute Routes request (Essentials tier, UTC departureTime)")
    ok(r_drive.get("ok") is True and r_drive.get("minutes") == 24
       and r_drive.get("distance_miles") == 12.3
       and "24 min drive" in r_drive.get("summary", "") and "I-93 S" in r_drive.get("summary", "")
       and "log" not in r_drive,
       "maps_travel_time drive returns minutes, 1-decimal miles, summary, strips log: %s" % r_drive)
    ok(connectors.is_tainted() is False, "maps_travel_time does NOT start taint")

    # 4b. maps_travel_time (transit) -> includes transitDetails in mask, returns only line + times
    FAKE_HTTP.calls.clear()
    r_transit = call_tool(
        "maps_travel_time",
        origin="Back Bay Station",
        destination="North Station",
        mode="transit",
    )
    c_transit = FAKE_HTTP.calls[-1]
    ok(c_transit["headers"]["X-Goog-FieldMask"] == "routes.duration,routes.distanceMeters,routes.description,routes.legs.steps.transitDetails"
       and r_transit.get("ok") is True and r_transit.get("minutes") == 30
       and r_transit.get("transit") == [{"line": "Orange Line", "departure_time": "8:15 AM", "arrival_time": "8:45 AM"}],
       "maps_travel_time transit requests transitDetails mask and returns only line + departure/arrival times: %s" % r_transit)
    ok(connectors.is_tainted() is False, "maps_travel_time transit does NOT start taint")

    # 4c. maps_compare_travel -> 2x2 matrix = 4 elements, does NOT start taint
    FAKE_HTTP.calls.clear()
    r_mat = call_tool(
        "maps_compare_travel",
        origins=["Origin A", "Origin B"],
        destinations=["Dest 1", "Dest 2"],
        mode="drive",
    )
    c_mat = FAKE_HTTP.calls[-1]
    ok(c_mat["method"] == "POST"
       and c_mat["url"] == "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
       and c_mat["headers"]["X-Goog-FieldMask"] == "originIndex,destinationIndex,duration,distanceMeters,condition"
       and "routingPreference" not in c_mat["body"],
       "maps_compare_travel sends exact Compute Route Matrix request")
    ok(r_mat.get("ok") is True and r_mat.get("count") == 4
       and r_mat["routes"][0]["origin_index"] == 0 and r_mat["routes"][0]["destination_index"] == 0
       and r_mat["routes"][0]["minutes"] == 10 and r_mat["routes"][0]["distance_miles"] == 3.0
       and r_mat["routes"][3]["condition"] == "ROUTE_NOT_FOUND" and r_mat["routes"][3]["minutes"] is None,
       "maps_compare_travel sorts pairs and formats minutes/miles/condition: %s" % r_mat)
    ok(connectors.is_tainted() is False, "maps_compare_travel does NOT start taint")

    # >5 origins or destinations rejected with zero HTTP calls
    FAKE_HTTP.calls.clear()
    r_mat_big = call_tool("maps_compare_travel", origins=["A"] * 6, destinations=["B"], mode="drive")
    ok(r_mat_big.get("ok") is False and r_mat_big.get("code") == "bad_input" and len(FAKE_HTTP.calls) == 0,
       "maps_compare_travel rejects >5 origins without calling Google")

    # 4d. maps_geocode -> exact URL, GET, no field mask, max 3 results, 5-decimal coords, NO taint
    FAKE_HTTP.calls.clear()
    r_geo = call_tool("maps_geocode", address="24 Beacon St, Boston, MA")
    c_geo = FAKE_HTTP.calls[-1]
    ok(c_geo["method"] == "GET"
       and c_geo["url"].startswith("https://geocode.googleapis.com/v4beta/geocode/address?addressQuery=")
       and "X-Goog-FieldMask" not in c_geo["headers"]
       and c_geo["headers"]["X-Goog-Api-Key"] == SENTINEL_KEY,
       "maps_geocode uses GET on exact geocode URL with key in header only and no field mask")
    ok(r_geo.get("ok") is True and r_geo.get("count") == 3 and len(r_geo.get("results") or []) == 3
       and r_geo["results"][0] == {
           "formatted_address": "0 Beacon St, Boston, MA 02108, USA",
           "lat": 42.35843,
           "lng": -71.06361,
           "place_id": "ChIJgeo0",
       },
       "maps_geocode caps at 3 results with formatted_address, 5-decimal lat/lng, place_id: %s" % r_geo)
    ok(connectors.is_tainted() is False, "maps_geocode does NOT start taint")

    # 4e. maps_find_place -> Places Text Search (New), Pro mask (no openNow), max 5 results, STARTS TAINT
    FAKE_HTTP.calls.clear()
    r_fp = call_tool("maps_find_place", query="coffee", near="Back Bay, Boston")
    c_fp = FAKE_HTTP.calls[-1]
    ok(c_fp["method"] == "POST"
       and c_fp["url"] == "https://places.googleapis.com/v1/places:searchText"
       and c_fp["headers"]["X-Goog-FieldMask"] == "places.id,places.displayName,places.formattedAddress,places.location"
       and c_fp["body"] == {"textQuery": "coffee near Back Bay, Boston", "pageSize": 5},
       "maps_find_place uses POST places:searchText with Pro field mask (no openNow) and pageSize=5")
    ok(r_fp.get("ok") is True and r_fp.get("untrusted") is True
       and r_fp.get("count") == 5 and len(r_fp.get("places") or []) == 5
       and r_fp["places"][0]["lat"] == 42.36012 and r_fp["places"][0]["lng"] == -71.05891,
       "maps_find_place caps at 5 results and marks untrusted=True: %s" % r_fp["places"][0])
    ok(connectors.is_tainted() is True, "maps_find_place starts 10-minute taint")

    # query > 120 chars rejected
    FAKE_HTTP.calls.clear()
    r_fp_long = call_tool("maps_find_place", query="x" * 121)
    ok(r_fp_long.get("ok") is False and r_fp_long.get("code") == "bad_input" and len(FAKE_HTTP.calls) == 0,
       "maps_find_place rejects query > 120 chars without calling Google")

    # 4f. maps_place_details -> GET Place Details (New), Pro mask (no regularOpeningHours), STARTS TAINT
    connectors.clear_taint()
    FAKE_HTTP.calls.clear()
    r_pd = call_tool("maps_place_details", place_id="ChIJplace1")
    c_pd = FAKE_HTTP.calls[-1]
    ok(c_pd["method"] == "GET"
       and c_pd["url"] == "https://places.googleapis.com/v1/places/ChIJplace1"
       and c_pd["headers"]["X-Goog-FieldMask"] == "id,displayName,formattedAddress,location",
       "maps_place_details uses GET /v1/places/<id> with Pro field mask")
    ok(r_pd.get("ok") is True and r_pd.get("untrusted") is True
       and r_pd["place"] == {
           "place_id": "ChIJplace1",
           "name": "Boston Public Library",
           "address": "700 Boylston St, Boston, MA 02116",
           "lat": 42.3494,
           "lng": -71.07837,
       },
       "maps_place_details returns expected place dict: %s" % r_pd)
    ok(connectors.is_tainted() is True, "maps_place_details starts 10-minute taint")

    # Bad place_id rejected
    FAKE_HTTP.calls.clear()
    r_pd_bad = call_tool("maps_place_details", place_id="../etc/passwd")
    ok(r_pd_bad.get("ok") is False and r_pd_bad.get("code") == "bad_input" and len(FAKE_HTTP.calls) == 0,
       "maps_place_details rejects path-traversal place_id")

    # 4g. Walk/bicycle modes, ZERO_RESULTS geocode, and HTTP 500 handling
    r_walk = call_tool("maps_travel_time", origin="Park St", destination="Copley", mode="walk")
    ok(r_walk.get("ok") is True and r_walk.get("mode") == "walk" and FAKE_HTTP.calls[-1]["body"]["travelMode"] == "WALK",
       "maps_travel_time walk sends travelMode=WALK")
    r_bike = call_tool("maps_travel_time", origin="Park St", destination="Copley", mode="bicycle")
    ok(r_bike.get("ok") is True and r_bike.get("mode") == "bicycle" and FAKE_HTTP.calls[-1]["body"]["travelMode"] == "BICYCLE",
       "maps_travel_time bicycle sends travelMode=BICYCLE")

    FAKE_HTTP.handler = lambda rec: (200, {}, b"{}")
    r_zero = call_tool("maps_geocode", address="Nowhereville 00000")
    ok(r_zero.get("ok") is True and r_zero.get("count") == 0 and r_zero.get("results") == [],
       "maps_geocode handles an empty v4 body (no match) cleanly")
    FAKE_HTTP.handler = lambda rec: (200, {}, json.dumps({"results": []}).encode("utf-8"))
    r_zero2 = call_tool("maps_geocode", address="Nowhereville 00000")
    ok(r_zero2.get("ok") is True and r_zero2.get("count") == 0 and r_zero2.get("results") == [],
       "maps_geocode handles an empty v4 results list cleanly")

    FAKE_HTTP.handler = lambda rec: (500, {}, b'{"error": {"message": "internal server raw"}}')
    r_500 = call_tool("maps_geocode", address="24 Beacon St")
    ok(r_500.get("ok") is False and r_500.get("code") == "maps_http" and "internal server raw" not in json.dumps(r_500),
       "HTTP 500 returns maps_http without leaking raw Google JSON")

    FAKE_HTTP.handler = fake_google_handler

    # =========================================================================
    print("5. Day-log remember settings: 'note' (default, no full addresses) vs 'details' vs 'none'")
    # =========================================================================
    note_rows = read_today_tool_rows()
    ok(len(note_rows) == 10, "all 10 successful tool calls wrote day-log rows under default 'note' (%d)" % len(note_rows))
    ok(note_rows[0]["text"] == "travel time: 24 min drive",
       "default 'note' row for maps_travel_time is short ('travel time: 24 min drive'): %r" % note_rows[0]["text"])
    all_note_text = "\n".join(r["text"] for r in note_rows)
    for addr_frag in ("100 Boylston", "1 Harborside", "700 Boylston", "0 Beacon St", "100 Main St"):
        ok(addr_frag not in all_note_text, "default 'note' day log omits full address %r" % addr_frag)

    # Switch remember to 'details': full addresses appear
    clear_today_db()
    connector_settings.set_remember("maps", "details", door="app_button", default="note")
    call_tool("maps_travel_time", origin="100 Boylston St, Boston, MA", destination="1 Harborside Dr, Boston, MA", mode="drive")
    det_rows = read_today_tool_rows()
    ok(len(det_rows) == 1 and "travel time: 24 min drive" in det_rows[0]["text"]
       and "100 Boylston St" in det_rows[0]["text"],
       "remember='details' includes full addresses: %r" % (det_rows[0]["text"] if det_rows else ""))

    # Switch remember to 'none': nothing written
    clear_today_db()
    connector_settings.set_remember("maps", "none", door="app_button", default="note")
    call_tool("maps_geocode", address="24 Beacon St, Boston, MA")
    ok(read_today_tool_rows() == [], "remember='none' writes no day-log rows")
    connector_settings.set_remember("maps", "note", door="app_button", default="note")

    # =========================================================================
    print("6. Daily caps, route_matrix element counting, clamping, midnight reset, numbers-only maps.db")
    # =========================================================================
    ok(kit._MAPS_DEFAULT_CAPS == {
        "routes": 290,
        "route_matrix": 290,
        "places_search": 145,
        "places_details": 145,
        "geocode": 290,
    }, "default daily caps match T055 Cloud caps (places_details 145, Pro SKU): %s" % kit._MAPS_DEFAULT_CAPS)

    ok(kit._maps_daily_cap("maps", "places_details") == 145,
       "places_details default daily cap is 145 (Pro SKU, 10% under free) with no maps.json")

    # Clamping: maps.json trying to raise above Cloud cap is clamped back down
    write_maps_json({"daily_caps": {"routes": 9999, "places_search": 500, "geocode": 3, "route_matrix": 5}})
    ok(kit._maps_daily_cap("maps", "routes") == 290 and kit._maps_daily_cap("maps", "places_search") == 145
       and kit._maps_daily_cap("maps", "geocode") == 3 and kit._maps_daily_cap("maps", "route_matrix") == 5,
       "maps.json lowers caps and clamps anything above Google's Cloud caps")

    # Call N+1 refused for geocode (cap=3) and resets next day via fake clock
    clear_maps_db()
    FAKE_EPOCH[0] = 1797180000  # 2026-12-13 NY
    FAKE_HTTP.calls.clear()
    g1 = call_tool("maps_geocode", address="1 Beacon St")
    g2 = call_tool("maps_geocode", address="2 Beacon St")
    g3 = call_tool("maps_geocode", address="3 Beacon St")
    g4 = call_tool("maps_geocode", address="4 Beacon St")
    ok(g1.get("ok") is True and g2.get("ok") is True and g3.get("ok") is True
       and g4.get("ok") is False and g4.get("code") == "daily_cap"
       and g4.get("msg") == "I've hit today's maps limit; it resets at midnight."
       and len(FAKE_HTTP.calls) == 3,
       "geocode calls 1..3 succeed, call 4 refused with daily_cap and no HTTP call: %s" % g4)

    # Route matrix counts elements (2x2 = 4 <= 5 succeeds; second 2x2 would be 8 > 5 -> refused)
    FAKE_HTTP.calls.clear()
    m1 = call_tool("maps_compare_travel", origins=["A", "B"], destinations=["C", "D"], mode="drive")
    m2 = call_tool("maps_compare_travel", origins=["A", "B"], destinations=["C", "D"], mode="drive")
    ok(m1.get("ok") is True and m2.get("ok") is False and m2.get("code") == "daily_cap"
       and len(FAKE_HTTP.calls) == 1,
       "route_matrix counts elements (4 <= 5 ok, 4+4 > 5 refused without HTTP call)")

    # Advance fake clock past midnight NY (+86400s -> 2026-12-14)
    FAKE_EPOCH[0] += 86400
    FAKE_HTTP.calls.clear()
    g_next = call_tool("maps_geocode", address="5 Beacon St")
    ok(g_next.get("ok") is True and len(FAKE_HTTP.calls) == 1,
       "daily cap resets after midnight (next day NY via fake clock)")

    # Verify maps.db schema and contents are numbers-only (day, api, n) and file mode is 600
    maps_db_path = os.path.join(RIVIA_DIR, "connectors", "maps", "maps.db")
    ok(stat.S_IMODE(os.stat(maps_db_path).st_mode) == 0o600, "maps.db has mode 600")
    db_rows = read_maps_db_rows()
    ok(db_rows == [
        ("2026-12-13", "geocode", 3),
        ("2026-12-13", "route_matrix", 4),
        ("2026-12-14", "geocode", 1),
    ], "maps.db stores only (day, api, n) counts: %s" % db_rows)
    remove_maps_json()

    # =========================================================================
    print("7. Sentinel key zero-leak test (echoed response, exception containing key, full file scan)")
    # =========================================================================
    clear_maps_db()

    def leaky_echo_handler(rec):
        # Simulate a pathological response echoing the API key
        return 200, {}, json.dumps({
            "results": [{
                "formattedAddress": "Echoed " + SENTINEL_KEY + " St",
                "location": {"latitude": 42.36, "longitude": -71.06},
                "placeId": "id-" + SENTINEL_KEY,
            }],
        }).encode("utf-8")

    FAKE_HTTP.handler = leaky_echo_handler
    r_echo = call_tool("maps_geocode", address="Echo Test")
    ok(r_echo.get("ok") is True and SENTINEL_KEY not in json.dumps(r_echo),
       "kit scrubs sentinel key if echoed in an API response: %s" % r_echo)

    def leaky_exc_handler(rec):
        raise RuntimeError("transport failed with header " + SENTINEL_KEY)

    FAKE_HTTP.handler = leaky_exc_handler
    r_exc = call_tool("maps_geocode", address="Exception Test")
    ok(r_exc.get("ok") is False and SENTINEL_KEY not in json.dumps(r_exc),
       "transport exception containing sentinel key never leaks key in return value: %s" % r_exc)

    # Scan ALL collected outputs, stderr logs, and EVERY file under TMP except KEY_FILE
    outputs_blob = json.dumps(COLLECTED_OUTPUTS, default=str)
    ok(SENTINEL_KEY not in outputs_blob, "sentinel key never appeared in any tool return value or ValueError")
    ok(SENTINEL_KEY not in CAPTURED_STDERR.getvalue(), "sentinel key never appeared in stderr logs")

    leaked_files = []
    abs_key_file = os.path.abspath(KEY_FILE)
    for root, _dirs, files in os.walk(TMP):
        for fname in files:
            fpath = os.path.abspath(os.path.join(root, fname))
            if fpath == abs_key_file:
                continue
            try:
                raw_bytes = open(fpath, "rb").read()
            except OSError:
                continue
            if SENTINEL_KEY.encode("utf-8") in raw_bytes:
                leaked_files.append(fpath)
    ok(leaked_files == [], "sentinel key appears in ZERO files under temp dir except maps.key: %s" % leaked_files)

finally:
    kit._MAPS_HTTP = ORIG_MAPS_HTTP
    kit._MAPS_NOW = ORIG_MAPS_NOW

print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
