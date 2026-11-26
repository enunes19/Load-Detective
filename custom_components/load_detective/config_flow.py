"""UI setup for Load Detective: pick the home power sensor and the devices to watch."""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from .boiler import parse_deliveries
from .classifier import THRESHOLD_SPECS, Settings, clean_overrides, validate_overrides
from .const import (
    CONF_BOILER_NAME,
    CONF_BOILER_ZONES,
    CONF_DEVICES,
    CONF_EXCLUDE,
    CONF_GROUPS,
    CONF_LEARN_DAYS,
    CONF_OIL_DELIVERIES,
    CONF_OIL_RATE,
    CONF_SOURCE,
    CONF_TANK_GALLONS,
    CONF_THRESHOLDS,
    DEFAULT_BOILER_NAME,
    CONF_WATTS,
    DEFAULT_LEARN_DAYS,
    DEFAULT_NAME,
    DOMAIN,
    GROUP_DOMAINS,
    WATCH_DOMAINS,
)
from .suggest import best_power_sensor, source_problem, suggest_devices

CONF_NAME = "name"
CONF_WATTS_TEXT = "watts_text"
CONF_DELIVERIES_TEXT = "oil_deliveries_text"


def _watts_to_text(watts: dict[str, float]) -> str:
    return "\n".join(f"{k}: {v:g}" for k, v in sorted(watts.items()))


def _parse_watts(value: str) -> float:
    """'110', or 'bulbs x watts' such as '6 x 9' (also '6x9' or '6*9'), as total watts."""
    text = value.strip().lower().replace("*", "x").replace("\u00d7", "x")
    if "x" in text:
        count, _sep, each = text.partition("x")
        total = float(count.strip()) * float(each.strip().removesuffix("w").strip())
    else:
        total = float(text.removesuffix("w").strip())
    if total <= 0:
        raise ValueError(value)
    return total


def _text_to_watts(text: str) -> dict[str, float]:
    """Parse 'entity_id: watts' lines. Raises ValueError on a bad line."""
    out: dict[str, float] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, val = line.rpartition(":")
        key = key.strip()
        if not sep or ("." not in key and key != "boiler"):
            raise ValueError(line)
        out[key] = _parse_watts(val)
    return out


def _deliveries_to_text(deliveries) -> str:
    return "\n".join(f"{d}: {float(g):g}" for d, g in sorted(deliveries))


def _thresholds_schema(current: dict[str, Any]) -> vol.Schema:
    """One number box per tunable detection threshold, pre-filled."""
    base = Settings()
    fields: dict[Any, Any] = {}
    for key, (low, high, step, unit) in THRESHOLD_SPECS.items():
        default = getattr(base, key)
        value = current.get(key, default)
        fields[vol.Optional(key, default=value)] = selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=low, max=high, step=step, unit_of_measurement=unit,
                mode=selector.NumberSelectorMode.BOX,
            )
        )
    return vol.Schema(fields)


def _devices_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(
                CONF_DEVICES, default=defaults.get(CONF_DEVICES, [])
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain=WATCH_DOMAINS, multiple=True)
            ),
            vol.Optional(
                CONF_GROUPS, default=defaults.get(CONF_GROUPS, [])
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=k, label=v)
                        for k, v in GROUP_DOMAINS.items()
                    ],
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(
                CONF_EXCLUDE, default=defaults.get(CONF_EXCLUDE, [])
            ): selector.EntitySelector(selector.EntitySelectorConfig(multiple=True)),
            vol.Optional(
                CONF_WATTS_TEXT,
                default=_watts_to_text(defaults.get(CONF_WATTS, {})),
            ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
            vol.Optional(
                CONF_LEARN_DAYS,
                default=defaults.get(CONF_LEARN_DAYS, DEFAULT_LEARN_DAYS),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=30, step=1, mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Optional(
                CONF_BOILER_ZONES, default=defaults.get(CONF_BOILER_ZONES, [])
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="climate", multiple=True)
            ),
            vol.Optional(
                CONF_BOILER_NAME,
                default=defaults.get(CONF_BOILER_NAME, DEFAULT_BOILER_NAME),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_DELIVERIES_TEXT,
                default=_deliveries_to_text(defaults.get(CONF_OIL_DELIVERIES, [])),
            ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
            vol.Optional(
                CONF_TANK_GALLONS, default=defaults.get(CONF_TANK_GALLONS, 0)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=2000, step=1, unit_of_measurement="gal",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_OIL_RATE, default=defaults.get(CONF_OIL_RATE, 0)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=5, step=0.01, unit_of_measurement="gal/h",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(CONF_THRESHOLDS): section(
                _thresholds_schema(defaults.get(CONF_THRESHOLDS, {})),
                {"collapsed": True},
            ),
        }
    )


class BadDeliveries(ValueError):
    pass


class BadThresholds(ValueError):
    pass


def _clean_devices(user_input: dict[str, Any]) -> dict[str, Any]:
    """Turn form input into stored options. Raises ValueError on bad input."""
    try:
        deliveries = parse_deliveries(user_input.get(CONF_DELIVERIES_TEXT, ""))
    except ValueError as err:
        raise BadDeliveries(str(err)) from err
    # Only thresholds that differ from the defaults are stored.
    thresholds = clean_overrides(user_input.get(CONF_THRESHOLDS, {}))
    if validate_overrides(thresholds):
        raise BadThresholds("thresholds out of range or contradictory")
    return {
        CONF_THRESHOLDS: thresholds,
        CONF_BOILER_ZONES: list(user_input.get(CONF_BOILER_ZONES, [])),
        CONF_BOILER_NAME: (user_input.get(CONF_BOILER_NAME) or DEFAULT_BOILER_NAME).strip(),
        CONF_OIL_DELIVERIES: [[d.isoformat(), g] for d, g in deliveries],
        CONF_TANK_GALLONS: float(user_input.get(CONF_TANK_GALLONS) or 0),
        CONF_OIL_RATE: float(user_input.get(CONF_OIL_RATE) or 0),
        CONF_DEVICES: list(user_input.get(CONF_DEVICES, [])),
        CONF_GROUPS: list(user_input.get(CONF_GROUPS, [])),
        CONF_EXCLUDE: list(user_input.get(CONF_EXCLUDE, [])),
        CONF_WATTS: _text_to_watts(user_input.get(CONF_WATTS_TEXT, "")),
        CONF_LEARN_DAYS: int(user_input.get(CONF_LEARN_DAYS, DEFAULT_LEARN_DAYS)),
    }


class LoadDetectiveConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    def _power_candidates(self):
        """(entity_id, name, unit, state) for every power sensor Home Assistant has."""
        out = []
        for st in self.hass.states.async_all("sensor"):
            if st.attributes.get("device_class") == "power":
                out.append((
                    st.entity_id,
                    st.attributes.get("friendly_name") or "",
                    st.attributes.get("unit_of_measurement"),
                    st.state,
                ))
        return out

    async def async_step_user(self, user_input=None):
        errors: dict[str, str] = {}
        if user_input is not None:
            chosen = self.hass.states.get(user_input[CONF_SOURCE])
            problem = source_problem(
                chosen.state if chosen else None,
                chosen.attributes.get("unit_of_measurement") if chosen else None,
            )
            if problem:
                errors[CONF_SOURCE] = problem
            else:
                await self.async_set_unique_id(user_input[CONF_SOURCE])
                self._abort_if_unique_id_configured()
                self._data = {
                    CONF_SOURCE: user_input[CONF_SOURCE],
                    CONF_NAME: user_input.get(CONF_NAME) or DEFAULT_NAME,
                }
                return await self.async_step_devices()

        # Pre-fill the sensor that looks most like a whole-home reading.
        suggested = (user_input or {}).get(CONF_SOURCE) or best_power_sensor(self._power_candidates())
        source_key = (
            vol.Required(CONF_SOURCE, default=suggested) if suggested else vol.Required(CONF_SOURCE)
        )
        schema = vol.Schema(
            {
                source_key: selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="sensor", device_class="power")
                ),
                vol.Optional(CONF_NAME, default=DEFAULT_NAME): selector.TextSelector(),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_devices(self, user_input=None):
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                options = _clean_devices(user_input)
            except BadDeliveries:
                errors[CONF_DELIVERIES_TEXT] = "invalid_deliveries"
            except BadThresholds:
                errors["base"] = "invalid_thresholds"
            except ValueError:
                errors[CONF_WATTS_TEXT] = "invalid_watts"
            else:
                return self.async_create_entry(
                    title=self._data[CONF_NAME], data=self._data, options=options
                )
        if user_input is None:
            # First visit: pre-select thermostats and dehumidifiers worth watching.
            defaults: dict[str, Any] = {CONF_DEVICES: self._suggested_devices()}
        else:
            defaults = user_input
        return self.async_show_form(
            step_id="devices",
            data_schema=_devices_schema(defaults),
            errors=errors,
        )

    def _suggested_devices(self) -> list[str]:
        found = [
            (st.entity_id, dict(st.attributes))
            for domain in ("climate", "humidifier")
            for st in self.hass.states.async_all(domain)
        ]
        return suggest_devices(found)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return LoadDetectiveOptionsFlow()


class LoadDetectiveOptionsFlow(config_entries.OptionsFlow):
    """Change which devices are watched (Configure button on the integration)."""

    async def async_step_init(self, user_input=None):
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                options = _clean_devices(user_input)
            except BadDeliveries:
                errors[CONF_DELIVERIES_TEXT] = "invalid_deliveries"
            except BadThresholds:
                errors["base"] = "invalid_thresholds"
            except ValueError:
                errors[CONF_WATTS_TEXT] = "invalid_watts"
            else:
                return self.async_create_entry(title="", data=options)
        current = dict(self.config_entry.options)
        return self.async_show_form(
            step_id="init", data_schema=_devices_schema(current), errors=errors
        )
