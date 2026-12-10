# rivia_battery.py: the tablet's battery reader, used by the hub's status and Rivia's check_myself.
from pathlib import Path

PS = Path("/sys/class/power_supply/battery")
DEVICE = "Galaxy Tab S7+"


def read_battery():
    """{battery_percent, status}, or None if the battery can't be read."""
    try:
        level = int((PS / "capacity").read_text().strip())
    except (OSError, ValueError):
        return None
    try:
        status = (PS / "status").read_text().strip()
    except OSError:
        status = "unknown"
    return {"battery_percent": level, "status": status}
