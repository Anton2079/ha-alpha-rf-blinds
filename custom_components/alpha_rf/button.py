"""Per-blind button to learn a secondary handheld remote, without pairing a motor."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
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
    async_add_entities([LearnSecondaryRemote(entry, engine, blind["id"]) for blind in engine.data["blinds"]])


class LearnSecondaryRemote(ButtonEntity):
    """Arm one blind to learn the next single-channel Open press."""

    _attr_has_entity_name = True
    _attr_name = "Learn secondary handheld remote"
    _attr_icon = "mdi:remote"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: ConfigEntry, engine: AlphaEngine, blind_id: str) -> None:
        self._engine = engine
        self._blind_id = blind_id
        self._attr_unique_id = f"{entry.entry_id}_learn_secondary_remote_{blind_id}"

    @property
    def device_info(self) -> dict:
        blind = self._engine.blind(self._blind_id)
        return {"identifiers": {(DOMAIN, blind["id"])}, "name": blind["name"],
                "manufacturer": "Alpha", "model": "Navigator RMS113"}

    async def async_press(self) -> None:
        self._engine.arm_remote_learning(self._blind_id)
