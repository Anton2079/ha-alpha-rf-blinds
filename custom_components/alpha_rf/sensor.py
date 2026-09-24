"""Secondary handheld remote learning status for each blind."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .engine import AlphaEngine


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    engine = hass.data[DOMAIN]["entries"][entry.entry_id]["engine"]
    async_add_entities([SecondaryRemoteStatus(entry, engine, blind["id"]) for blind in engine.data["blinds"]])


class SecondaryRemoteStatus(SensorEntity):
    """Show whether a remote has been learned and its decoded mapping."""

    _attr_has_entity_name = True
    _attr_name = "Secondary remote status"
    _attr_icon = "mdi:remote"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, engine: AlphaEngine, blind_id: str) -> None:
        self._engine = engine
        self._blind_id = blind_id
        self._attr_unique_id = f"{entry.entry_id}_secondary_remote_{blind_id}"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._engine.subscribe(self.async_write_ha_state))

    @property
    def native_value(self) -> str:
        return self._engine.remote_status(self._blind_id)

    @property
    def extra_state_attributes(self) -> dict:
        blind = self._engine.blind(self._blind_id)
        channel = blind.get("remote_channel")
        return {"receiver_connected": self._engine.receiver_connected,
                "rf_address": blind.get("remote_address"), "channel": channel,
                "channel_map": 1 << (channel - 1) if channel is not None else None}

    @property
    def device_info(self) -> dict:
        blind = self._engine.blind(self._blind_id)
        return {"identifiers": {(DOMAIN, blind["id"])}, "name": blind["name"],
                "manufacturer": "Alpha", "model": "Navigator RMS113"}
