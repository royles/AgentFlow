"""Five-field cron expressions: minute hour day-of-month month day-of-week.

Supports `*`, lists (`1,15`), ranges (`1-5`), steps (`*/15`, `9-17/2`), month and
weekday names (`jan`, `mon`), and the shortcuts @hourly, @daily, @weekly,
@monthly and @yearly. Day-of-week 0 and 7 are Sunday. As in standard cron, when
both day fields are restricted a day matches if either does.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.errors import BadRequest

SHORTCUTS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
             "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
_MONTHS = {name: index for index, name in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DAYS = {name: index for index, name in enumerate(["sun", "mon", "tue", "wed", "thu", "fri", "sat"])}
_FIELDS = (("minute", 0, 59, {}), ("hour", 0, 23, {}), ("day of month", 1, 31, {}), ("month", 1, 12, _MONTHS), ("day of week", 0, 7, _DAYS))


def _value(text: str, names: dict, label: str) -> int:
    text = text.lower()
    if text in names:
        return names[text]
    if not text.isdigit():
        raise BadRequest(f"{text!r} is not a valid {label}.")
    return int(text)


def _field(text: str, low: int, high: int, names: dict, label: str) -> set[int]:
    values: set[int] = set()
    for part in text.split(","):
        base, _, step_text = part.partition("/")
        step = int(step_text) if step_text.isdigit() and int(step_text) > 0 else None
        if step_text and step is None:
            raise BadRequest(f"{part!r}: the step in a {label} must be a positive number.")
        if base == "*":
            start, end = low, high
        elif "-" in base:
            first, _, last = base.partition("-")
            start, end = _value(first, names, label), _value(last, names, label)
        else:
            start = _value(base, names, label)
            end = high if step else start
        if not (low <= start <= high and low <= end <= high and start <= end):
            raise BadRequest(f"{part!r} is outside the {label} range {low}-{high}.")
        values.update(range(start, end + 1, step or 1))
    return values


class Cron:
    def __init__(self, expression: str):
        text = " ".join(str(expression or "").split()).lower()
        text = SHORTCUTS.get(text, text)
        parts = text.split(" ")
        if len(parts) != 5:
            raise BadRequest("A schedule needs five cron fields: minute hour day-of-month month day-of-week, such as 0 9 * * mon-fri.")
        sets = [_field(part, low, high, names, label) for part, (label, low, high, names) in zip(parts, _FIELDS)]
        self.minutes, self.hours, self.days, self.months, weekdays = sets
        self.weekdays = {0 if day == 7 else day for day in weekdays}
        self.any_day = parts[2] == "*"
        self.any_weekday = parts[4] == "*"
        self.expression = text

    def _day_matches(self, moment: datetime) -> bool:
        day_ok = moment.day in self.days
        weekday_ok = (moment.isoweekday() % 7) in self.weekdays
        if self.any_day and self.any_weekday:
            return True
        if self.any_day:
            return weekday_ok
        if self.any_weekday:
            return day_ok
        return day_ok or weekday_ok

    def next_after(self, after: datetime) -> datetime:
        """The first matching minute strictly after `after`, in `after`'s time zone."""
        moment = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = moment + timedelta(days=366 * 5)
        while moment < limit:
            if moment.month not in self.months:
                moment = (moment.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
                continue
            if not self._day_matches(moment):
                moment = moment.replace(hour=0, minute=0) + timedelta(days=1)
                continue
            if moment.hour not in self.hours:
                moment = moment.replace(minute=0) + timedelta(hours=1)
                continue
            if moment.minute not in self.minutes:
                moment += timedelta(minutes=1)
                continue
            return moment
        raise BadRequest("That schedule never runs.")


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or "UTC").strip() or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        raise BadRequest(f"Unknown time zone {name!r}. Use an IANA name such as Europe/London.") from None


def next_times(expression: str, timezone: str = "UTC", count: int = 5, after: datetime | None = None) -> list[datetime]:
    cron, tz = Cron(expression), zone(timezone)
    moment = (after or datetime.now(tz)).astimezone(tz)
    found = []
    for _ in range(max(1, min(count, 20))):
        # Step in local wall time, then normalise so a daylight-saving gap or overlap still advances.
        moment = cron.next_after(moment.replace(tzinfo=None)).replace(tzinfo=tz)
        found.append(moment)
    return found
