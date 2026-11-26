"""Setup helpers: suggest the whole-home sensor and the devices worth watching.

Pure Python, no Home Assistant imports, so it is easy to test. The config flow
turns Home Assistant states into the plain tuples used here.
"""
from __future__ import annotations

POWER_UNITS = ("W", "kW", "MW")
UNUSABLE_STATES = ("unavailable", "unknown", "")

# Words that suggest a sensor covers the whole house, and words that suggest it
# measures only one part of it (solar, battery, grid import/export, one circuit).
GOOD_HINTS = ("home", "house", "load", "total", "consumption", "usage", "whole", "mains")
BAD_HINTS = (
    "solar", "pv", "battery", "grid", "export", "import", "inverter", "generation",
    "production", "charge", "discharge", "charger", "ev_", "phase", "circuit", "plug",
)


def source_problem(state: str | None, unit: str | None) -> str | None:
    """Why a chosen sensor can't be used right now, as a config-flow error code."""
    if state is None or state in UNUSABLE_STATES:
        return "source_unavailable"
    if unit is not None and unit not in POWER_UNITS:
        return "source_bad_unit"
    try:
        # A whole-home load never goes below zero. Below zero means the sensor is net
        # grid power (import minus export), which hides what the house is using.
        if float(state) < -1e-6:
            return "source_negative"
    except (TypeError, ValueError):
        pass
    return None


def _score(entity_id: str, name: str) -> int:
    text = f"{entity_id} {name}".lower().replace(" ", "_")
    score = 2 * sum(1 for h in GOOD_HINTS if h in text)
    score -= 3 * sum(1 for h in BAD_HINTS if h in text)
    return score


def rank_power_sensors(candidates) -> list[str]:
    """Entity IDs, most likely whole-home sensor first.

    candidates: (entity_id, friendly name, unit, state) for every power sensor.
    Sensors that can't be read right now are left out.
    """
    scored = []
    for entity_id, name, unit, state in candidates:
        if source_problem(state, unit):
            continue
        try:
            value = abs(float(state)) * (1000 if unit == "kW" else 1)
        except (TypeError, ValueError):
            continue
        scored.append((-_score(entity_id, name or ""), -value, entity_id))
    scored.sort()
    return [entity_id for _s, _v, entity_id in scored]


def best_power_sensor(candidates) -> str | None:
    """The suggested default, or None when nothing looks like a whole-home sensor."""
    ranked = rank_power_sensors(candidates)
    if not ranked:
        return None
    names = {c[0]: c[1] or "" for c in candidates}
    return ranked[0] if _score(ranked[0], names[ranked[0]]) > 0 else None


def suggest_devices(entities) -> list[str]:
    """Devices worth watching by default: thermostats that report hvac_action, and dehumidifiers.

    entities: (entity_id, attributes dict) for climate and humidifier entities.
    """
    out = []
    for entity_id, attributes in entities:
        domain = entity_id.split(".", 1)[0]
        if domain == "humidifier" or (domain == "climate" and attributes.get("hvac_action") is not None):
            out.append(entity_id)
    return sorted(out)
