"""UI setup for Load Detective: pick the home power sensor and the devices to watch."""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector

from .boiler import fuel_spec, parse_deliveries
from .classifier import THRESHOLD_SPECS, Settings, clean_overrides, validate_overrides
from .const import (
    CONF_BOILER_NAME,
    CONF_BOILER_ZONES,
    CONF_DEVICES,
    CONF_ELECTRIC,
    CONF_EXCLUDE,
    CONF_FUEL,
    CONF_GROUPS,
    CONF_LEARN_DAYS,
    CONF_MEASURED,
    CONF_NETWORK,
    CONF_OIL_DELIVERIES,
    CONF_OIL_RATE,
    CONF_OIL_UNIT,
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
from .suggest import (
    DEVICE_SECTIONS,
    WATTS_MODES,
    add_wattage,
    best_power_sensor,
    describe_watts,
    source_problem,
    split_devices,
    suggest_devices,
    typical_watts,
)

CONF_NAME = "name"
CONF_WATTS_TEXT = "watts_text"  # old free-text box; still read if present
CONF_EDIT_WATTS = "edit_wattages"
W_ENTITY, W_COUNT, W_EACH, W_MODE, W_REMOVE, W_MORE = (
    "entity", "count", "watts_each", "mode", "remove", "add_another",
)
CONF_DELIVERIES_TEXT = "oil_deliveries_text"
HEATING_DOMAINS = ["climate", "switch", "binary_sensor", "input_boolean", "fan"]
ELECTRIC_CHOICES = {"water_heater": "Water heater", "dryer": "Dryer"}
FUEL_CHOICES = {
    "oil:gal": "Heating oil (gallons)",
    "oil:L": "Heating oil (litres)",
    "propane:gal": "Propane (gallons)",
    "propane:L": "Propane (litres)",
    "gas:therm": "Natural gas (therms)",
    "gas:ccf": "Natural gas (ccf, hundreds of cubic feet)",
    "gas:m3": "Natural gas (cubic metres)",
    "pellets:lb": "Wood pellets (pounds)",
    "pellets:kg": "Wood pellets (kilograms)",
    "pellets:bag": "Wood pellets (40 lb bags)",
}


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


def _per_base(choice: str | None) -> float:
    """How many of the chosen unit make one base unit (a gallon, a therm, a pound)."""
    return fuel_spec(choice)["per_base"]


def _deliveries_to_text(deliveries, per_base: float = 1.0) -> str:
    return "\n".join(f"{d}: {float(g) * per_base:.4g}" for d, g in sorted(deliveries))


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


SECTION_DEVICES = "devices"  # the entity list inside each device section
SECTION_NETWORK = "network"  # always-on gear: its own saved list, any kind of entity
SECTION_MEASURED = "measured"  # power sensors that report their own watts
SIMPLE_SECTIONS = ("grouping", "heating", "learning")  # sections of ordinary fields


def _flatten(user_input: dict[str, Any]) -> dict[str, Any]:
    """Turn the sectioned form input into one flat dict.

    Device sections each hold a list of devices; they are joined into CONF_DEVICES.
    Other sections' fields move up to the top level. The thresholds section stays
    nested because the rest of the code expects it that way.
    """
    flat: dict[str, Any] = {}
    devices: list[str] = []
    for key, value in user_input.items():
        if key in DEVICE_SECTIONS and isinstance(value, dict):
            devices.extend(d for d in value.get(SECTION_DEVICES, []) if d not in devices)
        elif key in (SECTION_NETWORK, SECTION_MEASURED) and isinstance(value, dict):
            conf = CONF_NETWORK if key == SECTION_NETWORK else CONF_MEASURED
            flat[conf] = [d for d in value.get(SECTION_DEVICES, [])]
        elif key in SIMPLE_SECTIONS and isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    if any(k in user_input for k in DEVICE_SECTIONS):
        flat[CONF_DEVICES] = devices
    return flat


def _multi_select(options: dict[str, str]):
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[selector.SelectOptionDict(value=k, label=v) for k, v in options.items()],
            multiple=True,
            mode=selector.SelectSelectorMode.LIST,
        )
    )


def _device_section(key: str, devices: list[str], expand: bool = False):
    return vol.Optional(key), section(
        vol.Schema(
            {
                vol.Optional(SECTION_DEVICES, default=devices): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=DEVICE_SECTIONS[key], multiple=True)
                )
            }
        ),
        {"collapsed": not (devices or expand)},
    )


def _devices_schema(defaults: dict[str, Any], in_gallons: bool = True, first_run: bool = False) -> vol.Schema:
    """The device/heating form, in labelled sections.

    defaults: saved options (oil amounts stored as gallons, in_gallons=True) or the
    values the user just typed (already in their chosen unit, in_gallons=False).
    """
    fuel = fuel_spec(defaults.get(CONF_FUEL), defaults.get(CONF_OIL_UNIT))["choice"]
    shown = _per_base(fuel) if in_gallons else 1.0
    deliveries_text = (
        _deliveries_to_text(defaults.get(CONF_OIL_DELIVERIES, []), shown)
        if in_gallons
        else defaults.get(CONF_DELIVERIES_TEXT, "")
    )
    parts = split_devices(defaults.get(CONF_DEVICES, []))
    fields: dict[Any, Any] = {}
    for key in DEVICE_SECTIONS:
        k, sec = _device_section(key, parts[key], expand=first_run and key == "hvac")
        fields[k] = sec
    network = list(defaults.get(CONF_NETWORK, []))
    fields[vol.Optional(SECTION_NETWORK)] = section(
        vol.Schema(
            {
                vol.Optional(SECTION_DEVICES, default=network): selector.EntitySelector(
                    selector.EntitySelectorConfig(multiple=True)
                )
            }
        ),
        {"collapsed": not network},
    )
    measured = list(defaults.get(CONF_MEASURED, []))
    fields[vol.Optional(SECTION_MEASURED)] = section(
        vol.Schema(
            {
                vol.Optional(SECTION_DEVICES, default=measured): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        domain="sensor", device_class="power", multiple=True
                    )
                )
            }
        ),
        {"collapsed": not measured},
    )
    fields[vol.Optional("grouping")] = section(
        vol.Schema(
            {
                vol.Optional(CONF_GROUPS, default=defaults.get(CONF_GROUPS, [])): _multi_select(GROUP_DOMAINS),
                vol.Optional(CONF_EXCLUDE, default=defaults.get(CONF_EXCLUDE, [])): selector.EntitySelector(
                    selector.EntitySelectorConfig(multiple=True)
                ),
            }
        ),
        {"collapsed": not defaults.get(CONF_GROUPS)},
    )
    fields[vol.Optional("heating")] = section(
        vol.Schema(
            {
                vol.Optional(
                    CONF_BOILER_ZONES, default=defaults.get(CONF_BOILER_ZONES, [])
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain=HEATING_DOMAINS, multiple=True)
                ),
                vol.Optional(
                    CONF_BOILER_NAME, default=defaults.get(CONF_BOILER_NAME, DEFAULT_BOILER_NAME)
                ): selector.TextSelector(),
                vol.Optional(CONF_FUEL, default=fuel): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=k, label=v) for k, v in FUEL_CHOICES.items()
                        ],
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(CONF_DELIVERIES_TEXT, default=deliveries_text): selector.TextSelector(
                    selector.TextSelectorConfig(multiline=True)
                ),
                vol.Optional(
                    CONF_TANK_GALLONS,
                    default=round(float(defaults.get(CONF_TANK_GALLONS) or 0) * shown, 1),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=100000, step=1, mode=selector.NumberSelectorMode.BOX
                    )
                ),
                vol.Optional(
                    CONF_OIL_RATE, default=round(float(defaults.get(CONF_OIL_RATE) or 0) * shown, 3)
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=200, step=0.01, mode=selector.NumberSelectorMode.BOX
                    )
                ),
            }
        ),
        {"collapsed": not defaults.get(CONF_BOILER_ZONES)},
    )
    fields[vol.Optional("learning")] = section(
        vol.Schema(
            {
                vol.Optional(
                    CONF_ELECTRIC, default=defaults.get(CONF_ELECTRIC, list(ELECTRIC_CHOICES))
                ): _multi_select(ELECTRIC_CHOICES),
                vol.Optional(
                    CONF_LEARN_DAYS, default=defaults.get(CONF_LEARN_DAYS, DEFAULT_LEARN_DAYS)
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(min=0, max=30, step=1, mode=selector.NumberSelectorMode.BOX)
                ),
            }
        ),
        {"collapsed": True},
    )
    fields[vol.Required(CONF_THRESHOLDS)] = section(
        _thresholds_schema(defaults.get(CONF_THRESHOLDS, {})), {"collapsed": True}
    )
    fields[vol.Optional(CONF_EDIT_WATTS, default=False)] = selector.BooleanSelector()
    return vol.Schema(fields)


class BadDeliveries(ValueError):
    pass


class BadThresholds(ValueError):
    pass


def _clean_devices(user_input: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """Turn form input into stored options. Raises ValueError on bad input.

    existing: the options already saved. Anything the form doesn't ask about (known
    wattages, loads the user named) is kept, so saving the form never loses it.
    """
    user_input = _flatten(user_input) | {CONF_THRESHOLDS: user_input.get(CONF_THRESHOLDS, {})}
    fuel = fuel_spec(user_input.get(CONF_FUEL), user_input.get(CONF_OIL_UNIT))["choice"]
    per = _per_base(fuel)
    try:
        deliveries = parse_deliveries(user_input.get(CONF_DELIVERIES_TEXT, ""), per)
    except ValueError as err:
        raise BadDeliveries(str(err)) from err
    # Only thresholds that differ from the defaults are stored.
    thresholds = clean_overrides(user_input.get(CONF_THRESHOLDS, {}))
    if validate_overrides(thresholds):
        raise BadThresholds("thresholds out of range or contradictory")
    cleaned = {
        CONF_THRESHOLDS: thresholds,
        CONF_BOILER_ZONES: list(user_input.get(CONF_BOILER_ZONES, [])),
        CONF_BOILER_NAME: (user_input.get(CONF_BOILER_NAME) or DEFAULT_BOILER_NAME).strip(),
        CONF_OIL_DELIVERIES: [[d.isoformat(), g] for d, g in deliveries],
        CONF_FUEL: fuel,
        CONF_TANK_GALLONS: float(user_input.get(CONF_TANK_GALLONS) or 0) / per,
        CONF_OIL_RATE: float(user_input.get(CONF_OIL_RATE) or 0) / per,
        CONF_ELECTRIC: [
            k for k in user_input.get(CONF_ELECTRIC, list(ELECTRIC_CHOICES)) if k in ELECTRIC_CHOICES
        ],
        CONF_DEVICES: list(user_input.get(CONF_DEVICES, [])),
        # gear that is already a watched device in another section is not counted twice
        CONF_NETWORK: [
            d
            for d in dict.fromkeys(user_input.get(CONF_NETWORK, []))
            if d not in set(user_input.get(CONF_DEVICES, []))
        ],
        CONF_MEASURED: list(dict.fromkeys(user_input.get(CONF_MEASURED, []))),
        CONF_GROUPS: list(user_input.get(CONF_GROUPS, [])),
        CONF_EXCLUDE: list(user_input.get(CONF_EXCLUDE, [])),
        CONF_WATTS: (
            _text_to_watts(user_input[CONF_WATTS_TEXT])
            if CONF_WATTS_TEXT in user_input
            else dict((existing or {}).get(CONF_WATTS, {}))
        ),
        CONF_LEARN_DAYS: int(user_input.get(CONF_LEARN_DAYS, DEFAULT_LEARN_DAYS)),
    }
    return {**(existing or {}), **cleaned}


class _WattageStepMixin:
    """The "known wattages" screens, shared by first setup and the Configure button.

    Instead of typing entity IDs, the user picks a device, says how many of it there
    are (bulbs on a switch) and how many watts each uses. Choosing a kind of device
    with no watts filled in pre-fills a typical value for that kind. Existing entries
    can be removed in the same screen, and "add another" keeps the screen open.
    """

    _options: dict[str, Any]
    _typical_for: str | None = None

    def _friendly_names(self) -> dict[str, str]:
        return {
            st.entity_id: st.attributes.get("friendly_name") or st.entity_id
            for st in self.hass.states.async_all()
        }

    async def _finish_flow(self):  # implemented by each flow
        raise NotImplementedError

    _new_devices: list[str] = []
    _want_more_watts = False

    async def _after_devices(self, user_input):
        """After the devices form: ask about devices that were just added, then finish."""
        self._want_more_watts = bool(user_input.get(CONF_EDIT_WATTS))
        previous = set(getattr(self, "_previous_devices", []))
        known = set(self._options.get(CONF_WATTS, {}))
        self._new_devices = [
            d
            for d in [*self._options.get(CONF_DEVICES, []), *self._options.get(CONF_NETWORK, [])]
            if d not in previous and d not in known
        ][:20]
        if self._new_devices:
            return self._new_watts_form()
        return await self._after_new_watts()

    async def _after_new_watts(self):
        if self._want_more_watts:
            return await self.async_step_wattages()
        return await self._finish_flow()

    def _new_watts_labels(self) -> dict[str, str]:
        names = self._friendly_names()
        labels: dict[str, str] = {}
        for entity_id in self._new_devices:
            label = names.get(entity_id, entity_id)
            if label in labels:
                label = f"{label} ({entity_id})"
            labels[label] = entity_id
        return labels

    def _new_watts_form(self, defaults=None):
        fields: dict[Any, Any] = {}
        for label, entity_id in self._new_watts_labels().items():
            typical = typical_watts(entity_id) if entity_id.startswith("light.") else None
            fields[vol.Optional(label, default=(defaults or {}).get(label, typical[0] if typical else 0))] = (
                selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=20000, step=0.5, unit_of_measurement="W",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                )
            )
        return self.async_show_form(step_id="new_watts", data_schema=vol.Schema(fields))

    async def async_step_new_watts(self, user_input=None):
        if user_input is None:
            return self._new_watts_form()
        watts = dict(self._options.get(CONF_WATTS, {}))
        for label, entity_id in self._new_watts_labels().items():
            value = float(user_input.get(label) or 0)
            if value > 0:
                watts[entity_id] = round(value, 2)
        self._options = {**self._options, CONF_WATTS: watts}
        return await self._after_new_watts()

    def _wattage_schema(self, defaults: dict[str, Any]) -> vol.Schema:
        watts = self._options.get(CONF_WATTS, {})
        names = self._friendly_names()
        fields: dict[Any, Any] = {}
        entity = defaults.get(W_ENTITY)
        fields[
            vol.Optional(W_ENTITY, **({"default": entity} if entity else {}))
        ] = selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain=sorted(
                    {*WATCH_DOMAINS, *(e.partition(".")[0] for e in self._options.get(CONF_NETWORK, []))}
                )
            )
        )
        fields[vol.Optional(W_COUNT, default=defaults.get(W_COUNT, 1))] = selector.NumberSelector(
            selector.NumberSelectorConfig(min=1, max=100, step=1, mode=selector.NumberSelectorMode.BOX)
        )
        fields[vol.Optional(W_EACH, default=defaults.get(W_EACH, 0))] = selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, max=20000, step=0.5, unit_of_measurement="W", mode=selector.NumberSelectorMode.BOX
            )
        )
        fields[vol.Optional(W_MODE, default=defaults.get(W_MODE, "any"))] = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[
                    selector.SelectOptionDict(value="any", label="Any (the usual choice)"),
                    selector.SelectOptionDict(value="cooling", label="Cooling only"),
                    selector.SelectOptionDict(value="heating", label="Heating only"),
                    selector.SelectOptionDict(value="fan_only", label="Fan only"),
                ],
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        )
        if watts:
            fields[vol.Optional(W_REMOVE, default=[])] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(
                            value=key,
                            label=f"{names.get(key.partition('|')[0], key)}: {value:g} W",
                        )
                        for key, value in sorted(watts.items())
                    ],
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            )
        fields[vol.Optional(W_MORE, default=False)] = selector.BooleanSelector()
        return vol.Schema(fields)

    def _wattage_form(self, defaults, errors=None, note=""):
        return self.async_show_form(
            step_id="wattages",
            data_schema=self._wattage_schema(defaults),
            errors=errors or {},
            description_placeholders={
                "current": describe_watts(self._options.get(CONF_WATTS, {}), self._friendly_names()),
                "note": note,
            },
        )

    async def async_step_wattages(self, user_input=None):
        if user_input is None:
            return self._wattage_form({})
        watts = dict(self._options.get(CONF_WATTS, {}))
        for key in user_input.get(W_REMOVE, []):
            watts.pop(key, None)
        self._options = {**self._options, CONF_WATTS: watts}
        entity = user_input.get(W_ENTITY)
        each = float(user_input.get(W_EACH) or 0)
        more = bool(user_input.get(W_MORE))
        if entity:
            if each <= 0:
                typical = typical_watts(entity)
                if typical:
                    note = (
                        f"A typical {typical[1]} uses about {typical[0]:g} W, so that is filled in. "
                        "Change it if yours is different, then press Submit."
                    )
                    return self._wattage_form({**user_input, W_EACH: typical[0]}, note=note)
                return self._wattage_form(user_input, errors={W_EACH: "watts_needed"})
            try:
                watts = add_wattage(
                    watts, entity, user_input.get(W_COUNT) or 1, each,
                    user_input.get(W_MODE) if user_input.get(W_MODE) in WATTS_MODES else None,
                )
            except ValueError:
                return self._wattage_form(user_input, errors={W_EACH: "watts_needed"})
            self._options = {**self._options, CONF_WATTS: watts}
        if more:
            return self._wattage_form({})
        return await self._finish_flow()


class LoadDetectiveConfigFlow(_WattageStepMixin, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._options: dict[str, Any] = {}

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
                errors["base"] = "invalid_deliveries"
            except BadThresholds:
                errors["base"] = "invalid_thresholds"
            except ValueError:
                errors["base"] = "invalid_watts"
            else:
                self._options = options
                return await self._after_devices(user_input)
        if user_input is None:
            # First visit: pre-select thermostats and dehumidifiers worth watching.
            defaults: dict[str, Any] = {CONF_DEVICES: self._suggested_devices()}
        else:
            defaults = _flatten(user_input)
        return self.async_show_form(
            step_id="devices",
            data_schema=_devices_schema(defaults, in_gallons=False, first_run=user_input is None),
            errors=errors,
        )

    async def _finish_flow(self):
        return self.async_create_entry(
            title=self._data[CONF_NAME], data=self._data, options=self._options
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


class LoadDetectiveOptionsFlow(_WattageStepMixin, config_entries.OptionsFlow):
    """Change which devices are watched (Configure button on the integration)."""

    _options: dict[str, Any] = {}

    async def _finish_flow(self):
        return self.async_create_entry(title="", data=self._options)

    async def async_step_init(self, user_input=None):
        errors: dict[str, str] = {}
        self._previous_devices = [
            *self.config_entry.options.get(CONF_DEVICES, []),
            *self.config_entry.options.get(CONF_NETWORK, []),
        ]
        if user_input is not None:
            try:
                options = _clean_devices(user_input, dict(self.config_entry.options))
            except BadDeliveries:
                errors["base"] = "invalid_deliveries"
            except BadThresholds:
                errors["base"] = "invalid_thresholds"
            except ValueError:
                errors["base"] = "invalid_watts"
            else:
                self._options = options
                return await self._after_devices(user_input)
        if user_input is not None:  # show what they typed again, with the error
            schema = _devices_schema(_flatten(user_input), in_gallons=False)
        else:
            schema = _devices_schema(dict(self.config_entry.options))
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
