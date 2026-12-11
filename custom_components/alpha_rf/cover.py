"""Individual Alpha blinds and native RF group covers."""

from __future__ import annotations

from homeassistant.components.cover import ATTR_POSITION, CoverDeviceClass, CoverEntity, CoverEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .engine import AlphaEngine


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    engine = hass.data[DOMAIN]["entries"][entry.entry_id]["engine"]
    entities: list[CoverEntity] = [AlphaBlind(entry, engine, blind["id"]) for blind in engine.data["blinds"]]
    entities.extend(AlphaGroup(entry, engine, group["id"]) for group in engine.data["groups"])
    async_add_entities(entities)


class AlphaBase(CoverEntity):
    _attr_has_entity_name = False
    _attr_device_class = CoverDeviceClass.SHADE
    _attr_assumed_state = True
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, engine: AlphaEngine, kind: str, object_id: str) -> None:
        self._entry = entry
        self._engine = engine
        self._kind = kind
        self._object_id = object_id
        self._attr_unique_id = f"{entry.entry_id}_{kind}_{object_id}"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.hass.data[DOMAIN]["entities"][self.entity_id] = (
            self._entry.entry_id, self._kind, self._object_id
        )
        self.async_on_remove(self._engine.subscribe(self.async_write_ha_state))

    async def async_will_remove_from_hass(self) -> None:
        self.hass.data[DOMAIN]["entities"].pop(self.entity_id, None)
        await super().async_will_remove_from_hass()

    async def async_open_cover(self, **_kwargs) -> None:
        await self._engine.send(self._members, "open")

    async def async_close_cover(self, **_kwargs) -> None:
        await self._engine.send(self._members, "close")

    async def async_stop_cover(self, **_kwargs) -> None:
        await self._engine.send(self._members, "stop")

    async def async_set_cover_position(self, **kwargs) -> None:
        await self._engine.set_position(self._members, kwargs[ATTR_POSITION])

    @property
    def supported_features(self) -> CoverEntityFeature:
        features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        if all(self._engine.calibrated(blind_id) for blind_id in self._members):
            features |= CoverEntityFeature.SET_POSITION
        return features

    @property
    def available(self) -> bool:
        return all(self._engine.can_control(blind_id) for blind_id in self._members)


class AlphaBlind(AlphaBase):
    def __init__(self, entry: ConfigEntry, engine: AlphaEngine, blind_id: str) -> None:
        super().__init__(entry, engine, "blind", blind_id)
        self._members = [blind_id]

    @property
    def name(self) -> str:
        return self._engine.blind(self._object_id)["name"]

    @property
    def device_class(self) -> CoverDeviceClass:
        return (CoverDeviceClass.CURTAIN if self._engine.blind(self._object_id).get("sideways")
                else CoverDeviceClass.SHADE)

    @property
    def is_closed(self) -> bool | None:
        state = self._engine.blind(self._object_id)["state"]
        return True if state == "closed" else False if state == "open" else None

    @property
    def current_cover_position(self) -> int | None:
        return self._engine.position(self._object_id) if self._engine.calibrated(self._object_id) else None

    @property
    def is_opening(self) -> bool:
        return self._engine.motion_direction(self._object_id) == "open"

    @property
    def is_closing(self) -> bool:
        return self._engine.motion_direction(self._object_id) == "close"

    @property
    def extra_state_attributes(self) -> dict:
        return {"position_confidence": self._engine.position_confidence(self._object_id)}

    @property
    def device_info(self) -> dict:
        blind = self._engine.blind(self._object_id)
        return {"identifiers": {(DOMAIN, blind["id"])}, "name": blind["name"],
                "manufacturer": "Alpha", "model": "Navigator RMS113"}


class AlphaGroup(AlphaBase):
    def __init__(self, entry: ConfigEntry, engine: AlphaEngine, group_id: str) -> None:
        super().__init__(entry, engine, "group", group_id)

    @property
    def _members(self) -> list[str]:
        return self._engine.group(self._object_id)["members"]

    @property
    def name(self) -> str:
        return self._engine.group(self._object_id)["name"]

    @property
    def device_info(self) -> dict:
        return {"identifiers": {(DOMAIN, f"group_{self._object_id}")},
                "name": self.name, "manufacturer": "Alpha RF",
                "model": "Blind group"}

    @property
    def is_closed(self) -> bool | None:
        states = {self._engine.blind(blind_id)["state"] for blind_id in self._members}
        if states == {"closed"}:
            return True
        if "open" in states:
            return False
        return None

    @property
    def current_cover_position(self) -> int | None:
        return self._engine.group_position(self._object_id)

    @property
    def is_opening(self) -> bool:
        return bool(self._members) and all(self._engine.motion_direction(blind_id) == "open"
                                           for blind_id in self._members)

    @property
    def is_closing(self) -> bool:
        return bool(self._members) and all(self._engine.motion_direction(blind_id) == "close"
                                           for blind_id in self._members)

    @property
    def extra_state_attributes(self) -> dict:
        statuses = {self._engine.position_confidence(blind_id) for blind_id in self._members}
        return {"position_confidence": statuses.pop() if len(statuses) == 1 else "mixed"}
