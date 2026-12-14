"""Pure calendar query boundaries; weekly slots are not dated attendance sessions."""
import calendar
import re
from datetime import date, datetime, timedelta, timezone


def schedule_date_window(query: str, *, today: date | None = None) -> dict[str, str]:
    today = today or datetime.now(timezone(timedelta(hours=7))).date()
    dates = []
    for match in re.finditer(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b", query):
        text = match.group()
        if "-" in text:
            dates.append(date.fromisoformat(text))
        else:
            parts = [int(p) for p in text.split("/")]
            year = parts[2] if len(parts) == 3 else today.year
            if year < 100:
                year += 2000
            dates.append(date(year, parts[1], parts[0]))
    lowered = query.casefold()
    if dates:
        start, end = dates[0], dates[-1]
    elif "hôm qua" in lowered:
        start = end = today - timedelta(days=1)
    elif "ngày mai" in lowered:
        start = end = today + timedelta(days=1)
    elif "tuần" in lowered:
        start = today - timedelta(days=today.weekday())
        if "tuần tới" in lowered or "tuần sau" in lowered:
            start += timedelta(days=7)
        end = start + timedelta(days=6)
    elif "tháng này" in lowered:
        start = today.replace(day=1)
        end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    elif "hôm nay" in lowered:
        start = end = today
    else:
        start, end = today, today + timedelta(days=60)
    if end < start:
        raise ValueError("Ngày kết thúc phải từ ngày bắt đầu trở đi.")
    return {"fromDate": start.isoformat(), "toDate": end.isoformat()}
