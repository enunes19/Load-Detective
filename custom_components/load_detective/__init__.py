"""Load Detective: estimate appliance energy from one whole-home power sensor."""
from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .classifier import TEACHABLE, clean_overrides
from .const import CONF_NAMED_LOADS, CONF_SOURCE, CONF_THRESHOLDS, DOMAIN
from .discovery import same_size
from .naming import slug
from .renames import rename_in_config

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SERVICE_TEACH = "teach_appliance"
TEACH_SCHEMA = vol.Schema(
    {
        vol.Required("appliance"): vol.In(list(TEACHABLE)),
        vol.Optional("minutes", default=90): vol.All(vol.Coerce(int), vol.Range(min=15, max=360)),
        vol.Optional("entry_id"): cv.string,
    }
)

SERVICE_NAME_LOAD = "name_load"
NAME_LOAD_SCHEMA = vol.Schema(
    {
        vol.Required("watts"): vol.All(vol.Coerce(float), vol.Range(min=20, max=20000)),
        vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=40)),
        vol.Optional("entry_id"): cv.string,
    }
)
SERVICE_REMOVE_LOAD = "remove_named_load"
REMOVE_LOAD_SCHEMA = vol.Schema(
    {vol.Required("name"): cv.string, vol.Optional("entry_id"): cv.string}
)

APPLIANCE_NAMES = {"water_heater": "water heater element", "dryer": "dryer"}


def _describe(appliance: str, found: dict) -> str:
    if appliance == "water_heater":
        return f"a steady step of about {found['step_kw']} kW lasting {found['minutes']:.0f} minutes"
    return (
        f"swings of about {found['swing_kw']} kW, peaking {found['peak_kw']} kW above the baseline, "
        f"over {found['minutes']:.0f} minutes"
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    def pick_entry(call: ServiceCall):
        entries = [
            e for e in hass.config_entries.async_entries(DOMAIN) if getattr(e, "runtime_data", None)
        ]
        wanted = call.data.get("entry_id")
        if wanted:
            entries = [e for e in entries if e.entry_id == wanted]
        if not entries:
            raise ServiceValidationError("Load Detective isn't running, so there is nothing to do.")
        if len(entries) > 1:
            raise ServiceValidationError(
                "There is more than one Load Detective set up. Add entry_id to say which one."
            )
        return entries[0]

    async def handle_name_load(call: ServiceCall) -> dict:
        entry = pick_entry(call)
        detective = entry.runtime_data
        name = call.data["name"].strip()
        key = slug(name)
        if not key:
            raise ServiceValidationError("Please give it a name with letters or numbers in it.")
        saved = [dict(x) for x in entry.options.get(CONF_NAMED_LOADS, [])]
        if any(slug(str(x.get("name", ""))) == key for x in saved):
            raise ServiceValidationError(f"There is already a load called {name}.")
        want = call.data["watts"] / 1000
        close = [c for c in detective.clusters if same_size(c["kw"], want) or same_size(want, c["kw"])]
        if not close:
            listed = ", ".join(f"{c['watts']} W" for c in detective.clusters) or "none yet"
            raise ServiceValidationError(
                f"I haven't found an unnamed load near {call.data['watts']:g} W. "
                f"Unnamed loads right now: {listed}."
            )
        cluster = min(close, key=lambda c: abs(c["kw"] - want))
        saved.append({"name": name, "kw": cluster["kw"], "minutes": cluster["minutes"]})
        # Saving the options reloads the integration; pulses and learning are kept.
        hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_NAMED_LOADS: saved})
        message = (
            f"{name} is now tracked: about {cluster['watts']} W, usually {cluster['minutes']:.0f} minutes "
            "at a time. It has its own power and energy sensors (look for it under Load Detective). "
            "Energy before now isn't revised."
        )
        persistent_notification.async_create(
            hass, message, title="Load Detective: named load", notification_id=f"{DOMAIN}_named"
        )
        return {"name": name, "watts": cluster["watts"], "message": message}

    async def handle_remove_load(call: ServiceCall) -> dict:
        entry = pick_entry(call)
        key = slug(call.data["name"])
        saved = [dict(x) for x in entry.options.get(CONF_NAMED_LOADS, [])]
        kept = [x for x in saved if slug(str(x.get("name", ""))) != key]
        if len(kept) == len(saved):
            names = ", ".join(str(x.get("name")) for x in saved) or "none"
            raise ServiceValidationError(f"No named load called {call.data['name']}. Named loads: {names}.")
        hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_NAMED_LOADS: kept})
        return {"removed": call.data["name"]}

    async def handle_teach(call: ServiceCall) -> dict:
        entry = pick_entry(call)
        appliance = call.data["appliance"]
        name = APPLIANCE_NAMES[appliance]
        try:
            result = await entry.runtime_data.async_teach(appliance, call.data["minutes"])
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

        if result["changed"]:
            thresholds = clean_overrides({**entry.options.get(CONF_THRESHOLDS, {}), **result["overrides"]})
            # Saving the options reloads the integration; learned wattages are kept.
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, CONF_THRESHOLDS: thresholds}
            )
            message = (
                f"Load Detective measured your {name}: {_describe(appliance, result['found'])}. "
                "It will recognise that from now on. Energy already counted isn't revised. "
                "You can see or change the new values under Configure > Detection thresholds."
            )
        else:
            message = (
                f"Load Detective already recognises your {name} in that window, "
                "so nothing was changed."
            )
        persistent_notification.async_create(
            hass, message, title="Load Detective: teach", notification_id=f"{DOMAIN}_teach"
        )
        return {"changed": result["changed"], "thresholds": result["overrides"], "message": message}

    hass.services.async_register(
        DOMAIN,
        SERVICE_TEACH,
        handle_teach,
        schema=TEACH_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_NAME_LOAD, handle_name_load, schema=NAME_LOAD_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_REMOVE_LOAD, handle_remove_load, schema=REMOVE_LOAD_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    @callback
    def follow_rename(event) -> None:
        """A referenced entity was renamed: update the saved setup and keep what was learned."""
        old = event.data.get("old_entity_id")
        new = event.data.get("entity_id")
        if not old or not new or old == new:
            return
        data, options, changed = rename_in_config(entry.data, entry.options, old, new)
        if not changed:
            return
        _LOGGER.info("Load Detective: %s was renamed to %s; updating its setup", old, new)
        detective = getattr(entry, "runtime_data", None)
        if detective is not None:
            detective.rename_entity(old, new)
        update = {"data": data, "options": options}
        if data.get(CONF_SOURCE) != entry.data.get(CONF_SOURCE):
            update["unique_id"] = data[CONF_SOURCE]
        hass.config_entries.async_update_entry(entry, **update)

    @callback
    def is_rename(data) -> bool:
        # Home Assistant insists an event filter is a @callback, or it refuses to listen.
        return data.get("action") == "update" and "old_entity_id" in data

    entry.async_on_unload(
        hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, follow_rename, event_filter=is_rename)
    )
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Options changed (devices added/removed): start over with the new list."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
