"""Boiler helpers: combine heating zones, count heating hours, estimate oil.

Pure Python, no Home Assistant imports.

A multi-zone boiler counts as running whenever any zone is calling for heat.
Heating hours are kept per local day. Oil is estimated as heating hours x a
rate in gallons per heating hour, either entered by the user or worked out
from deliveries: the gallons delivered at one fill-up are what was burned
since the previous fill-up.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

BOILER_ID = "load_detective.boiler"
KWH_PER_GALLON = 40.6  # No. 2 heating oil, about 138,500 BTU per US gallon

# Fuels a heating system can burn. Amounts are kept in the fuel's base unit
# (gallons, therms, pounds); `units` says how many of each unit make one base unit.
# Energy content is typical, not exact: gas varies by region and pellets by brand.
HEAT_MODES = ("heating", "on")  # a thermostat "heating", or a stove/furnace switch "on"

FUELS = {
    "oil": {
        "label": "oil", "base": "gal", "kwh_per_base": 40.6,  # No. 2 heating oil
        "units": {"gal": 1.0, "L": 3.785411784},
    },
    "propane": {
        "label": "propane", "base": "gal", "kwh_per_base": 26.8,  # about 91,500 BTU/gal
        "units": {"gal": 1.0, "L": 3.785411784},
    },
    "gas": {
        "label": "gas", "base": "therm", "kwh_per_base": 29.307,  # 1 therm = 100,000 BTU
        "units": {"therm": 1.0, "ccf": 0.9643, "m3": 2.7311},
    },
    "pellets": {
        "label": "pellets", "base": "lb", "kwh_per_base": 2.22,  # about 7,600 BTU/lb
        "units": {"lb": 1.0, "kg": 0.45359237, "bag": 1 / 40},  # a bag is 40 lb
    },
}
UNIT_LABELS = {"gal": "gal", "L": "L", "therm": "therm", "ccf": "ccf", "m3": "m³",
               "lb": "lb", "kg": "kg", "bag": "bags"}
DEFAULT_FUEL = "oil:gal"


def fuel_spec(choice: str | None, legacy_unit: str | None = None) -> dict:
    """Describe the chosen fuel and unit.

    choice: "fuel:unit" such as "oil:L" or "pellets:bag". legacy_unit is the old
    oil-only setting ("gal" or "L"), used when choice is missing. An unknown or
    mismatched choice falls back to oil in gallons.
    """
    if not choice and legacy_unit in ("gal", "L"):
        choice = f"oil:{legacy_unit}"
    fuel, _sep, unit = (choice or DEFAULT_FUEL).partition(":")
    info = FUELS.get(fuel)
    if info is None or unit not in info["units"]:
        fuel, unit = "oil", "gal"
        info = FUELS["oil"]
    return {
        "choice": f"{fuel}:{unit}",
        "fuel": fuel,
        "label": info["label"],
        "unit": unit,
        "unit_label": UNIT_LABELS[unit],
        "base": info["base"],
        "per_base": info["units"][unit],  # typed units per base unit
        "kwh_per_base": info["kwh_per_base"],
    }


def all_unit_factors() -> dict[str, float]:
    """unit label -> typed units per base unit, for every fuel (used to read old totals)."""
    out = {}
    for info in FUELS.values():
        for unit, per in info["units"].items():
            out.setdefault(UNIT_LABELS[unit], per)
    return out
MIN_COVERAGE = 0.5  # need heating hours for at least half of a delivery period


def merge_zones(zone_changes: dict[str, list]) -> list[tuple[float, str | None]]:
    """Combine each zone's (ts, mode) changes into boiler (ts, "on"/None) changes.

    A zone is calling when its mode is "heating" (a thermostat) or "on" (a switch,
    such as a pellet stove's). The first change of each
    zone is its state at the start of the history.
    """
    events = []
    for eid, changes in zone_changes.items():
        for ts, mode in changes:
            events.append((ts, eid, mode in HEAT_MODES))
    events.sort(key=lambda e: e[0])
    calling: set[str] = set()
    out: list[tuple[float, str | None]] = []
    last = object()
    for ts, eid, on in events:
        if on:
            calling.add(eid)
        else:
            calling.discard(eid)
        state = "on" if calling else None
        if out and out[-1][0] == ts:  # several zones reported at the same instant
            out.pop()
            last = out[-1][1] if out else object()
        if state != last:
            out.append((ts, state))
            last = state
    return out


def add_hours(daily: dict[str, float], intervals, start_ts: float, end_ts: float, tz) -> float:
    """Add on-time from (start, end|None) intervals within [start_ts, end_ts] to
    daily[local ISO date]. Returns hours added."""
    total = 0.0
    for a, b in intervals:
        b = end_ts if b is None else b
        a, b = max(a, start_ts), min(b, end_ts)
        while a < b:
            local = datetime.fromtimestamp(a, tz)
            midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), tz)
            seg_end = min(b, midnight.timestamp())
            hrs = (seg_end - a) / 3600
            key = local.date().isoformat()
            daily[key] = daily.get(key, 0.0) + hrs
            total += hrs
            a = seg_end
    return total


def _days(after: date, through: date):
    d = after + timedelta(days=1)
    while d <= through:
        yield d
        d += timedelta(days=1)


def _tracked_fraction(d: date, since_ts: float, tz) -> float:
    """How much of local day d was tracked, given tracking started at since_ts."""
    start = datetime.combine(d, datetime.min.time(), tz).timestamp()
    end = datetime.combine(d + timedelta(days=1), datetime.min.time(), tz).timestamp()
    if since_ts <= start:
        return 1.0
    if since_ts >= end:
        return 0.0
    return (end - since_ts) / (end - start)


def _hours_between(daily, after: date, through: date, since_ts: float, tz):
    """(hours, tracked days, total days) for days in (after, through].

    Tracked days are fractional: the day tracking started counts only for
    the part after it started.
    """
    hours = 0.0
    tracked = 0.0
    total = 0
    for d in _days(after, through):
        total += 1
        frac = _tracked_fraction(d, since_ts, tz)
        if frac > 0:
            tracked += frac
            hours += daily.get(d.isoformat(), 0.0)
    return hours, tracked, total


def calibrate(deliveries, daily, since_ts: float, tz):
    """Gallons per heating hour from consecutive deliveries.

    deliveries: list of (date, gallons). Each delivery's gallons are taken as
    oil burned since the previous delivery. A period only counts if heating
    hours were tracked for at least MIN_COVERAGE of it; the untracked part is
    assumed to have had the same average heating as the tracked part.
    Returns (rate or None, list of per-period details).
    """
    ds = sorted(deliveries)
    periods = []
    gal_sum = hrs_sum = 0.0
    for (d0, _g0), (d1, g1) in zip(ds, ds[1:]):
        hours, tracked, total = _hours_between(daily, d0, d1, since_ts, tz)
        coverage = tracked / total if total else 0.0
        used = coverage >= MIN_COVERAGE and hours > 0.5
        scaled = hours / coverage if coverage else 0.0
        periods.append(
            {
                "from": d0.isoformat(),
                "to": d1.isoformat(),
                "gallons": g1,
                "heating_hours": round(scaled, 1),
                "coverage": round(coverage, 2),
                "used": used,
            }
        )
        if used:
            gal_sum += g1
            hrs_sum += scaled
    rate = gal_sum / hrs_sum if hrs_sum > 0 else None
    return rate, periods


def since_last_delivery(deliveries, daily, since_ts: float, tz, today: date):
    """Heating hours since the last delivery, scaled up if tracking started later.

    Returns (hours or None, estimated: bool, last delivery date or None).
    """
    if not deliveries:
        return None, False, None
    last = max(deliveries)[0]
    if today <= last:
        return 0.0, False, last
    hours, tracked, total = _hours_between(daily, last, today, since_ts, tz)
    if tracked <= 0:
        return None, False, last
    if tracked < total - 1e-6:
        return hours * total / tracked, True, last
    return hours, False, last


LITRES_PER_GALLON = 3.785411784


def parse_deliveries(text: str, per_gallon: float = 1.0) -> list[tuple[date, float]]:
    """'YYYY-MM-DD: amount' per line, as gallons. Raises ValueError on a bad line.

    per_gallon: how many of the typed unit make one gallon (1 for gallons,
    LITRES_PER_GALLON when the amounts are typed in litres).
    """
    out = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        day, sep, gallons = line.partition(":")
        if not sep:
            raise ValueError(line)
        amount = gallons.strip().lower()
        for suffix in (
            "gallons", "gallon", "gal", "litres", "liters", "litre", "liter", "l",
            "therms", "therm", "ccf", "m3", "m\u00b3", "pounds", "pound", "lbs", "lb",
            "kg", "bags", "bag",
        ):
            if amount.endswith(suffix):
                amount = amount[: -len(suffix)]
                break
        g = float(amount.strip()) / per_gallon
        if g <= 0:
            raise ValueError(line)
        out.append((date.fromisoformat(day.strip()), g))
    return sorted(out)
