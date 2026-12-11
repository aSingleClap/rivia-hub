"""Test-only fixture app for verifying plug-and-play app loading and kit isolation."""
import rivia_appkit as kit


def greet() -> dict:
    return kit.ok(greeting="hi")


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
    return kit.ok(marked=True, count=count, day=kit.today())
