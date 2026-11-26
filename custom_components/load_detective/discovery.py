"""Find loads nobody told Load Detective about: pulses, clusters, and matching.

Pure Python, no Home Assistant imports.

A *pulse* is a load that switched on (the whole-home power stepped up) and later
switched off (it stepped back down by about the same amount). A refrigerator
compressor, a sump pump, a dishwasher heating cycle and a charger all leave
pulses. Pulses of about the same size are grouped into a *cluster*; a cluster
that repeats day after day is a recurring load the user can give a name.

Input is the same regular STEP_S grid of kW values the classifier uses.
"""
from __future__ import annotations

from datetime import datetime

STEP_S = 30

MIN_STEP_KW = 0.09  # smaller steps are lost in the sensor's wobble (about +-0.05 kW)
EDGE_WINDOW = 6  # samples compared on each side of a possible edge (3 minutes)
MIN_PULSE_MINUTES = 4.0  # shorter ones are smeared by the 3-minute edge window
MAX_PULSE_MINUTES = 240.0
EDGE_SPREAD = 4  # an edge is the strongest change within this many samples

# Clustering and reporting
SIZE_TOLERANCE = 0.25  # pulses within 25% (plus a small constant) are the same load
SIZE_FLOOR_KW = 0.06  # edges are measured to about +-0.03 kW, so small loads need slack
MIN_RECURRING_COUNT = 4
MIN_RECURRING_DAYS = 3
MIN_CYCLING_COUNT = 12
MIN_CYCLING_HOURS = 10  # a cycling motor runs around the clock
MAX_CYCLING_GAP_MIN = 120.0

# Pulses are kept for this long, and at most this many.
KEEP_DAYS = 21
MAX_PULSES = 4000


def same_size(kw: float, center: float) -> bool:
    """True when a pulse of kw looks like the load whose typical size is center."""
    return abs(kw - center) <= max(SIZE_FLOOR_KW + 0.01, SIZE_TOLERANCE * center)


def _median(values):
    s = sorted(values)
    n = len(s)
    if not n:
        return None
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2


def _edges(values, min_kw):
    """Strongest step changes as (index, signed kW), in time order."""
    n = len(values)
    w = EDGE_WINDOW
    delta = [0.0] * n
    for i in range(w, n - w + 1):
        before = [v for v in values[i - w:i] if v is not None]
        after = [v for v in values[i:i + w] if v is not None]
        if len(before) < w - 1 or len(after) < w - 1:
            continue
        delta[i] = _median(after) - _median(before)
    out = []
    i = 0
    while i < n:
        if abs(delta[i]) < min_kw:
            i += 1
            continue
        sign = 1 if delta[i] > 0 else -1
        j = i
        best = i
        while j < n and delta[j] * sign >= min_kw:
            if abs(delta[j]) > abs(delta[best]):
                best = j
            j += 1
        out.append((best, delta[best]))
        i = max(j, best + EDGE_SPREAD)
    return out


def find_pulses(times, values, min_kw: float = MIN_STEP_KW):
    """Pair step-ups with the following step-down of about the same size.

    Returns (pulses, open_pulses). A pulse is (start_ts, end_ts, kw). An open
    pulse is (start_ts, kw) for a step-up that hasn't been followed by a
    matching step-down yet.
    """
    pulses = []
    open_ups: list[tuple[int, float]] = []
    for idx, step in _edges(values, min_kw):
        if step > 0:
            open_ups.append((idx, step))
            continue
        size = -step
        match = None
        for k in range(len(open_ups) - 1, -1, -1):
            up_idx, up_size = open_ups[k]
            minutes = (idx - up_idx) * STEP_S / 60
            if minutes > MAX_PULSE_MINUTES:
                break
            if minutes < MIN_PULSE_MINUTES:
                continue
            if abs(up_size - size) <= max(0.05, 0.3 * max(up_size, size)):
                match = k
                break
        if match is not None:
            up_idx, up_size = open_ups.pop(match)
            pulses.append((times[up_idx], times[idx], round((up_size + size) / 2, 4)))
    last_ts = times[-1] if times else 0
    still_open = [
        (times[i], round(s, 4))
        for i, s in open_ups
        if (last_ts - times[i]) / 60 <= MAX_PULSE_MINUTES
    ]
    return pulses, still_open


def drop_explained(pulses, rule_spans, change_ts, pad_s: float = 90.0):
    """Remove pulses that the rules or a watched device already account for.

    rule_spans: (start_ts, end_ts) of events the pattern rules found.
    change_ts: timestamps when a watched device switched.
    """
    spans = sorted(rule_spans)
    changes = sorted(change_ts)
    kept = []
    for start, end, kw in pulses:
        if any(a <= end and start <= b for a, b in spans):
            continue
        if any(abs(t - start) <= pad_s or abs(t - end) <= pad_s for t in changes):
            continue
        kept.append((start, end, kw))
    return kept


def merge_pulses(old, new, now_ts: float):
    """Add new pulses to the saved list, dropping duplicates and old ones."""
    cutoff = now_ts - KEEP_DAYS * 86400
    seen = {(round(p[0]), round(p[1])) for p in old}
    merged = [p for p in old if p[1] >= cutoff]
    for p in new:
        key = (round(p[0]), round(p[1]))
        if key not in seen and p[1] >= cutoff:
            seen.add(key)
            merged.append(p)
    merged.sort()
    return merged[-MAX_PULSES:]


def _local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts)


def cluster_pulses(pulses, named_kw=(), observed_days: float = 0.0, local=_local):
    """Group pulses by size and describe the groups worth showing the user.

    named_kw: typical sizes (kW) of loads the user has already named; pulses of
    those sizes are left out. observed_days: how long pulses have been collected,
    for the energy-per-day estimate. local: timestamp -> datetime in local time.
    Returns clusters, biggest energy first, each a dict.
    """
    usable = [p for p in pulses if not any(same_size(p[2], c) for c in named_kw)]
    usable.sort(key=lambda p: p[2])
    groups: list[list] = []
    for p in usable:
        if groups and same_size(p[2], _median([q[2] for q in groups[-1]])):
            groups[-1].append(p)
        else:
            groups.append([p])

    clusters = []
    for group in groups:
        count = len(group)
        if count < MIN_RECURRING_COUNT:
            continue
        starts = sorted(p[0] for p in group)
        days = {local(t).date() for t in starts}
        hours = {local(t).hour for t in starts}
        kw = _median([p[2] for p in group])
        minutes = _median([(p[1] - p[0]) / 60 for p in group])
        gaps = [(b - a) / 60 for a, b in zip(starts, starts[1:])]
        gap = _median(gaps) if gaps else None
        cycling = (
            count >= MIN_CYCLING_COUNT
            and len(hours) >= MIN_CYCLING_HOURS
            and gap is not None
            and gap <= MAX_CYCLING_GAP_MIN
        )
        if not cycling and len(days) < MIN_RECURRING_DAYS:
            continue
        span_days = max(observed_days, (starts[-1] - starts[0]) / 86400, 1.0)
        kwh_day = sum(p[2] * (p[1] - p[0]) / 3600 for p in group) / span_days
        clusters.append(
            {
                "watts": int(round(kw * 1000)),
                "kw": round(kw, 4),
                "minutes": round(minutes, 1),
                "count": count,
                "days": len(days),
                "kind": "cycling" if cycling else "recurring",
                "kwh_per_day": round(kwh_day, 2),
                "typical_hours": [] if cycling else sorted(
                    h for h in hours if sum(1 for t in starts if local(t).hour == h) >= max(2, count // 3)
                ),
                "hint": _hint(kw, minutes, cycling),
            }
        )
    clusters.sort(key=lambda c: -c["kwh_per_day"])
    return clusters


def _hint(kw: float, minutes: float, cycling: bool) -> str:
    if cycling and kw < 0.45:
        return "Cycles around the clock: probably a refrigerator, freezer or similar"
    if cycling:
        return "Cycles around the clock: perhaps a pump, dehumidifier or compressor"
    if kw < 0.45:
        return "A small load that comes and goes"
    if minutes >= 20:
        return "A long recurring cycle: perhaps a dishwasher, washer, charger or pump"
    return "A short recurring burst of power"


def match_named(pulses, open_pulses, named, now_ts: float):
    """Which pulses belong to which named load.

    named: list of (key, typical_kw, longest_open_seconds). Returns
    {key: [(start_ts, end_ts_or_None, kw)]}. A pulse goes to the named load closest
    in size, if it is the same size. A step-up that hasn't ended yet counts as
    "still on" only for a while (a refrigerator doesn't run for hours), so a
    lasting rise in the house's base load isn't mistaken for it.
    """
    out: dict[str, list] = {}
    if not named:
        return out

    def owner(kw):
        best = None
        for key, center, longest in named:
            if same_size(kw, center):
                gap = abs(kw - center)
                if best is None or gap < best[0]:
                    best = (gap, key, longest)
        return best

    for start, end, kw in pulses:
        found = owner(kw)
        if found:
            out.setdefault(found[1], []).append((start, end, kw))
    for start, kw in open_pulses:
        found = owner(kw)
        if found and now_ts - start <= found[2]:
            out.setdefault(found[1], []).append((start, None, kw))
    return out


def open_limit_s(minutes: float) -> float:
    """How long a named load's unfinished pulse may be treated as still running."""
    return max(30.0, 2.0 * float(minutes or 0)) * 60
