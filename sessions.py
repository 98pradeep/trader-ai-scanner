"""sessions.py - the US stock market's 23-hour day (Nasdaq and NYSE Arca, from Sunday Dec 6, 2026).

New York time, Monday to Friday:
  🌙 overnight    9:00 pm - 4:00 am   (starts Sunday 9 pm; belongs to the NEXT trading day)
  🌅 pre-market   4:00 am - 9:30 am
  🔔 regular      9:30 am - 4:00 pm   (1:00 pm on early-close days)
  🌆 after-hours  4:00 pm - 8:00 pm   (5:00 pm on early-close days)
  ⏸️ pause        8:00 pm - 9:00 pm   (exchanges' daily maintenance hour)
  closed          Friday 8 pm - Sunday 9 pm, and exchange holidays
Outside regular hours fewer people trade: spreads are wider, prices jump more and only LIMIT orders make sense, so
each session has its own, stricter rules below. Research and paper trading only. Nothing here places orders.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
LAUNCH = datetime(2026, 12, 6, 21, 0, tzinfo=NY)          # first overnight session
HOLIDAYS = {date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
            date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
            date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31),
            date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24)}
EARLY_CLOSE = {date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26)}

# per-session rules: how often to scan, how many charts, position size vs normal, trading-cost multiplier,
# and which stocks are liquid enough (price, $ traded on the last full day)
PROFILE = {
    "regular":   {"label": "Regular hours", "emoji": "🔔", "every_min": 5, "checks": None, "size": 1.0, "cost_mult": 1.0,
                  "min_price": 1.0, "min_dollar_vol": 10e6},
    "pre":       {"label": "Pre-market", "emoji": "🌅", "every_min": 10, "checks": 40, "size": 0.5, "cost_mult": 2.5,
                  "min_price": 5.0, "min_dollar_vol": 50e6},
    "post":      {"label": "After-hours", "emoji": "🌆", "every_min": 10, "checks": 40, "size": 0.5, "cost_mult": 2.5,
                  "min_price": 5.0, "min_dollar_vol": 50e6},
    "overnight": {"label": "Overnight", "emoji": "🌙", "every_min": 15, "checks": 30, "size": 0.25, "cost_mult": 4.0,
                  "min_price": 10.0, "min_dollar_vol": 200e6},
    "pause":     {"label": "Daily pause", "emoji": "⏸️"},
    "closed":    {"label": "Closed", "emoji": "💤"},
}
EXTENDED = ("pre", "post", "overnight")
EXIT_BY = {"regular": "Day trade: be out by 3:50 pm.",
           "pre": "Day trade: be out by 3:50 pm (the regular session follows at 9:30).",
           "post": "After-hours trade: be out by 7:50 pm, before the 8 pm pause.",
           "overnight": "Overnight trade: be out by 9:25 am, before the regular open."}


def trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def _hours(d: date):
    """(regular end, after-hours end) in minutes for a trading day."""
    return (780, 1020) if d in EARLY_CLOSE else (960, 1200)


def now_ny(now=None) -> datetime:
    return (now or datetime.now(NY)).astimezone(NY)


def session(now=None) -> str:
    """'overnight' | 'pre' | 'regular' | 'post' | 'pause' | 'closed' at this moment."""
    t = now_ny(now)
    d, m = t.date(), t.hour * 60 + t.minute
    night_ok = t >= LAUNCH or m < 240 and t.date() > LAUNCH.date()
    if m >= 1260:                                   # 9 pm - midnight: overnight session of the NEXT trading day
        return "overnight" if night_ok and trading_day(d + timedelta(days=1)) and t >= LAUNCH else "closed"
    if not trading_day(d):
        return "closed"
    if m < 240:
        return "overnight" if night_ok else "closed"
    reg_end, post_end = _hours(d)
    if m < 570:
        return "pre"
    if m < reg_end:
        return "regular"
    if m < post_end:
        return "post"
    if m < 1260 and trading_day(d + timedelta(days=1)) and post_end == 1200:
        return "pause"
    return "closed"


def is_trading(now=None) -> bool:
    return session(now) in ("pre", "regular", "post", "overnight")


def label(s=None, now=None) -> str:
    s = s or session(now)
    p = PROFILE[s]
    return f"{p['emoji']} {p['label']}"


def session_of_minute(m: int) -> str:
    """Session for a candle's New York minute of the day (ignores weekends / holidays)."""
    if m >= 1260 or m < 240:
        return "overnight"
    if m < 570:
        return "pre"
    if m < 960:
        return "regular"
    if m < 1200:
        return "post"
    return "pause"


def next_open(now=None) -> datetime:
    """When the next trading session starts (now, if one is running)."""
    t = now_ny(now).replace(second=0, microsecond=0)
    for _ in range(60 * 24 * 6 // 15):
        if is_trading(t):
            return t
        t += timedelta(minutes=15)
        t = t.replace(minute=t.minute // 15 * 15)
    return t


def seconds_to_next_open(now=None) -> float:
    return max(0.0, (next_open(now) - now_ny(now)).total_seconds())


def status_line(now=None) -> str:
    s = session(now)
    if s in ("pause", "closed"):
        n = next_open(now)
        return f"{label(s)} · next session {label(session(n))} at {n:%a %-I:%M %p} ET"
    return f"{label(s)} (New York {now_ny(now):%-I:%M %p})"
