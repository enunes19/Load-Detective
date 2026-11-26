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
from .const import CONF_SOURCE, CONF_THRESHOLDS, DOMAIN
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

APPLIANCE_NAMES = {"water_heater": "water heater element", "dryer": "dryer"}


def _describe(appliance: str, found: dict) -> str:
    if appliance == "water_heater":
        return f"a steady step of about {found['step_kw']} kW lasting {found['minutes']:.0f} minutes"
    return (
        f"swings of about {found['swing_kw']} kW, peaking {found['peak_kw']} kW above the baseline, "
        f"over {found['minutes']:.0f} minutes"
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async def handle_teach(call: ServiceCall) -> dict:
        entries = [
            e for e in hass.config_entries.async_entries(DOMAIN) if getattr(e, "runtime_data", None)
        ]
        wanted = call.data.get("entry_id")
        if wanted:
            entries = [e for e in entries if e.entry_id == wanted]
        if not entries:
            raise ServiceValidationError("Load Detective isn't running, so there is nothing to teach.")
        if len(entries) > 1:
            raise ServiceValidationError(
                "There is more than one Load Detective set up. Add entry_id to say which one."
            )
        entry = entries[0]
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

    entry.async_on_unload(
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            follow_rename,
            event_filter=lambda data: data.get("action") == "update" and "old_entity_id" in data,
        )
    )
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Options changed (devices added/removed): start over with the new list."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
