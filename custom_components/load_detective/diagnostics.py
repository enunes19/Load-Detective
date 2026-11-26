"""Download diagnostics for Load Detective.

Home Assistant shows this as "Download diagnostics" in the integration's
three-dot menu. The file holds everything needed to reproduce a detection
problem: settings, what was learned, recent events and the last 24 hours of
the home power sensor, in the same format tools/backtest.py reads:

    python3 tools/backtest.py load_detective-diagnostics.json --events

It contains entity IDs of the devices you watch and your power readings, but no
passwords or tokens. Look it over before attaching it to a public issue.
"""
from __future__ import annotations

import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .classifier import LABEL_NAMES, grid_payload
from .const import DOMAIN

HISTORY_HOURS = 24


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    integration = await async_get_integration(hass, DOMAIN)
    out: dict[str, Any] = {
        "integration_version": str(integration.version),
        "home_assistant_version": HA_VERSION,
        "timezone": str(hass.config.time_zone),
        "config": {**entry.data, **entry.options},
    }
    det = getattr(entry, "runtime_data", None)
    if det is None:
        out["note"] = "Load Detective is not running, so there is nothing more to report."
        return out

    now = time.time()
    samples = await det.async_source_history(HISTORY_HOURS)
    src = hass.states.get(det.source)
    out.update(
        {
            "source": {
                "entity_id": det.source,
                "state": src.state if src else None,
                "unit": src.attributes.get("unit_of_measurement") if src else None,
                "readings_in_history": len(samples),
            },
            "thresholds_changed": det.thresholds,
            "thresholds_in_use": asdict(det.settings),
            "learned_devices": {k: m.summary() for k, m in sorted(det.models.items())},
            "current_kw": {LABEL_NAMES[k]: v for k, v in det.current.items()},
            "recent_events": det.events,
            "unnamed_loads": det.clusters,
            "named_loads": det.named,
            "pulses_collected": len(det.pulses),
            "oil": det.oil,
            "open_repairs": det.open_issues,
            "device_changes_last_6h": {
                eid: [[_iso(ts), mode] for ts, mode in changes]
                for eid, changes in det.changes.items()
            },
            "source_history": grid_payload(samples, now - HISTORY_HOURS * 3600, now),
        }
    )
    return out
