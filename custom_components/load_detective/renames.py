"""Follow entity renames. Pure Python, no Home Assistant imports.

If someone renames the home power sensor, a watched thermostat or a boiler zone
in Home Assistant, the saved setup still names the old entity ID and Load
Detective would quietly stop working. This rewrites the references.
"""
from __future__ import annotations

from .const import (
    CONF_BOILER_ZONES,
    CONF_DEVICES,
    CONF_EXCLUDE,
    CONF_MEASURED,
    CONF_NETWORK,
    CONF_SOURCE,
    CONF_WATTS,
)

LIST_OPTIONS = (CONF_DEVICES, CONF_BOILER_ZONES, CONF_EXCLUDE, CONF_NETWORK, CONF_MEASURED)


def _swap_key(key: str, old: str, new: str) -> str:
    """Rename a device key like 'climate.home' or 'climate.home|cooling'."""
    if key == old:
        return new
    if key.startswith(old + "|"):
        return new + key[len(old):]
    return key


def _rename_lists_and_watts(values: dict, old: str, new: str):
    """Rewrite the device lists and wattages in one settings dict; returns (dict, changed)."""
    values = dict(values)
    changed = False
    for name in LIST_OPTIONS:
        items = values.get(name)
        if isinstance(items, list) and old in items:
            values[name] = [new if item == old else item for item in items]
            changed = True
    watts = values.get(CONF_WATTS)
    if isinstance(watts, dict) and any(_swap_key(k, old, new) != k for k in watts):
        values[CONF_WATTS] = {_swap_key(k, old, new): v for k, v in watts.items()}
        changed = True
    return values, changed


def rename_in_config(data: dict, options: dict, old: str, new: str):
    """Return (data, options, changed) with every reference to `old` pointing at `new`.

    The setup is read from data and options together, so both are checked.
    """
    new_data, changed_data = _rename_lists_and_watts(data, old, new)
    new_options, changed_options = _rename_lists_and_watts(options, old, new)
    changed = changed_data or changed_options
    if new_data.get(CONF_SOURCE) == old:
        new_data[CONF_SOURCE] = new
        changed = True
    return new_data, new_options, changed


def rename_model_keys(keys, old: str, new: str) -> dict[str, str]:
    """Map old device keys to new ones for the keys that change."""
    return {k: _swap_key(k, old, new) for k in keys if _swap_key(k, old, new) != k}
