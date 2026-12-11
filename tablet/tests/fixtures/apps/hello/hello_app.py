"""Test-only fixture app for verifying plug-and-play app loading, kit isolation, logging, and Google API calls."""
import rivia_appkit as kit

HELLO_SCOPE = "https://www.googleapis.com/auth/hello.fake"
HELLO_API_URL = "https://www.googleapis.com/hello/v1/info"


def greet() -> dict:
    return kit.ok(greeting="hi")


def mark_summary(note: str = "ping") -> str:
    return "Add hello mark '%s'" % str(note)


def mark(note: str = "ping") -> dict:
    con = kit.open_db("hello")
    try:
        con.execute(
            "create table if not exists marks("
            "id integer primary key autoincrement, day text not null, at text not null, note text not null)"
        )
        con.execute(
            "insert into marks(day, at, note) values(?, ?, ?)",
            (kit.today(), kit.now().isoformat(), str(note)),
        )
        count = con.execute("select count(*) from marks").fetchone()[0]
    finally:
        con.close()
    return kit.ok(
        marked=True,
        count=count,
        day=kit.today(),
        log={
            "note": "Added hello mark '%s'." % str(note),
            "details": "Total marks: %d." % count,
        },
    )


def peek(topic: str = "marks") -> dict:
    con = kit.open_db("hello")
    try:
        has_tbl = con.execute("select 1 from sqlite_master where type='table' and name='marks'").fetchone()
        count = con.execute("select count(*) from marks").fetchone()[0] if has_tbl else 0
    finally:
        con.close()
    return kit.ok(
        topic=str(topic),
        count=count,
        log={
            "note": "Checked hello %s." % str(topic),
            "details": "Found %d mark(s)." % count,
        },
    )


def cloud_info(item: str = "greeting") -> dict:
    status, data = kit.google_request(
        "hello",
        "GET",
        HELLO_API_URL,
        params={"item": str(item)},
        scopes=[HELLO_SCOPE],
    )
    if status == 0 and isinstance(data, dict) and data.get("ok") is False:
        return data
    if status != 200:
        return kit.fail("google_http", "HTTP %d" % status)
    return kit.ok(
        item=str(item),
        remote=data,
        log={
            "note": "Checked hello cloud %s." % str(item),
            "details": "Got %s." % (data.get("value") if isinstance(data, dict) else "ok"),
        },
    )
