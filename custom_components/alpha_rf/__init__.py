"""Alpha Navigator RMS113 blinds for Home Assistant."""

from __future__ import annotations

import asyncio
import copy
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store

from .const import DOMAIN, STORE_VERSION
from .engine import AlphaEngine
from .transport import receive_loop, transmit, transmitter_available

PLATFORMS = [Platform.COVER, Platform.BUTTON, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, _config: dict[str, Any]) -> bool:
    hass.data.setdefault(DOMAIN, {"entries": {}, "entities": {}})

    async def send_action(call: ServiceCall) -> None:
        requested = call.data[ATTR_ENTITY_ID]
        entity_ids = [requested] if isinstance(requested, str) else requested
        grouped: dict[str, set[str]] = {}
        for entity_id in entity_ids:
            identity = hass.data[DOMAIN]["entities"].get(entity_id)
            if identity is None:
                raise HomeAssistantError(f"Unknown Alpha cover: {entity_id}")
            entry_id, kind, object_id = identity
            engine = hass.data[DOMAIN]["entries"][entry_id]["engine"]
            blind_ids = [object_id] if kind == "blind" else engine.group(object_id)["members"]
            grouped.setdefault(entry_id, set()).update(blind_ids)
        for entry_id, blind_ids in grouped.items():
            engine = hass.data[DOMAIN]["entries"][entry_id]["engine"]
            try:
                await engine.send(sorted(blind_ids), call.data["command"])
            except (RuntimeError, ValueError) as err:
                raise HomeAssistantError(str(err)) from err

    async def position_action(call: ServiceCall) -> None:
        requested = call.data[ATTR_ENTITY_ID]
        entity_ids = [requested] if isinstance(requested, str) else requested
        grouped: dict[str, set[str]] = {}
        for entity_id in entity_ids:
            identity = hass.data[DOMAIN]["entities"].get(entity_id)
            if identity is None:
                raise HomeAssistantError(f"Unknown Alpha cover: {entity_id}")
            entry_id, kind, object_id = identity
            engine = hass.data[DOMAIN]["entries"][entry_id]["engine"]
            blind_ids = [object_id] if kind == "blind" else engine.group(object_id)["members"]
            grouped.setdefault(entry_id, set()).update(blind_ids)
        for entry_id, blind_ids in grouped.items():
            engine = hass.data[DOMAIN]["entries"][entry_id]["engine"]
            try:
                await engine.set_position(sorted(blind_ids), call.data["position"])
            except (RuntimeError, ValueError) as err:
                raise HomeAssistantError(str(err)) from err

    hass.services.async_register(
        DOMAIN, "send", send_action,
        schema=vol.Schema({vol.Required(ATTR_ENTITY_ID): vol.Any(str, [str]),
                           vol.Required("command"): vol.In(("open", "close", "stop"))}),
    )
    hass.services.async_register(
        DOMAIN, "set_position", position_action,
        schema=vol.Schema({vol.Required(ATTR_ENTITY_ID): vol.Any(str, [str]),
                           vol.Required("position"): vol.All(int, vol.Range(min=0, max=100))}),
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    store = Store(hass, STORE_VERSION, f"alpha_rf_{entry.entry_id}")
    data = await store.async_load()
    if data is None:
        data = copy.deepcopy(entry.data["bootstrap"])
        await store.async_save(data)

    async def save(updated: dict) -> None:
        await store.async_save(copy.deepcopy(updated))

    async def send(entity_id: str, timings: list[int]) -> None:
        await transmit(hass, entity_id, timings)

    engine = AlphaEngine(data, save, send, lambda entity_id: transmitter_available(hass, entity_id))
    await engine.recover_after_restart()
    tasks = [
        entry.async_create_background_task(
            hass, receive_loop(hass, proxy, engine), f"{DOMAIN}_receive_{proxy}"
        )
        for proxy in data["proxies"]
    ]
    hass.data[DOMAIN]["entries"][entry.entry_id] = {"engine": engine, "tasks": tasks}
    @callback
    def proxy_state_changed(_event) -> None:
        engine._notify()

    entry.async_on_unload(async_track_state_change_event(hass, data["proxies"], proxy_state_changed))
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if entry.data.get("setup_method") == "pair":
        draft_store = Store(hass, STORE_VERSION, "alpha_rf_pairing_draft")
        draft = await draft_store.async_load()
        if draft and {blind["id"] for blind in draft.get("blinds", [])} == {blind["id"] for blind in data["blinds"]}:
            await draft_store.async_remove()
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    result = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if result:
        runtime = hass.data[DOMAIN]["entries"].pop(entry.entry_id)
        runtime["engine"].cancel_remote_learning()
        await runtime["engine"].shutdown()
        for task in runtime["tasks"]:
            task.cancel()
        await asyncio.gather(*runtime["tasks"], return_exceptions=True)
        for entity_id, identity in list(hass.data[DOMAIN]["entities"].items()):
            if identity[0] == entry.entry_id:
                hass.data[DOMAIN]["entities"].pop(entity_id)
    return result
