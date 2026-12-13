"""Timetable helpers. A schedule is a list of slots: {"day": "MON", "start": "09:00", "end": "11:50"}."""

DAYS = {"MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"}


def _minutes(hhmm):
    h, m = str(hhmm).split(":")
    return int(h) * 60 + int(m)


def slots_overlap(a, b):
    if a["day"] != b["day"]:
        return False
    return _minutes(a["start"]) < _minutes(b["end"]) and _minutes(b["start"]) < _minutes(a["end"])


def schedules_conflict(schedule_a, schedule_b):
    """Return the first pair of overlapping slots, or None."""
    for a in schedule_a or []:
        for b in schedule_b or []:
            if slots_overlap(a, b):
                return {"slot": a, "otherSlot": b}
    return None


def describe(schedule):
    return ", ".join(f'{s["day"]} {s["start"]}-{s["end"]}' for s in schedule or [])
