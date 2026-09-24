"""Home Assistant transmitter and ESPHome receive adapters."""

from __future__ import annotations

import asyncio
import logging

from aioesphomeapi import APIClient, RadioFrequencyCapability, RadioFrequencyInfo
from homeassistant.components.radio_frequency import async_get_transmitters, async_send_command
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from rf_protocols import ModulationType, RadioFrequencyCommand

from .const import FREQUENCY
from .engine import AlphaEngine
from .protocol import decode_timings

_LOGGER = logging.getLogger(__name__)


class AlphaCommand(RadioFrequencyCommand):
    """Dynamic OOK frame for one RMS113 channel map."""

    def __init__(self, timings: list[int]) -> None:
        super().__init__(frequency=FREQUENCY, modulation=ModulationType.OOK)
        self._timings = timings

    def get_raw_timings(self) -> list[int]:
        return self._timings


def compatible_transmitters(hass: HomeAssistant) -> list[str]:
    return async_get_transmitters(hass, FREQUENCY, ModulationType.OOK)


def transmitter_available(hass: HomeAssistant, entity_id: str) -> bool:
    state = hass.states.get(entity_id)
    if state is None or state.state in ("unavailable", "unknown"):
        return False
    try:
        return entity_id in compatible_transmitters(hass)
    except Exception:
        return False


async def transmit(hass: HomeAssistant, entity_id: str, timings: list[int]) -> None:
    await async_send_command(hass, entity_id, AlphaCommand(timings))


async def receive_loop(hass: HomeAssistant, entity_id: str, engine: AlphaEngine) -> None:
    """Subscribe using the matching ESPHome entry's existing API credentials."""
    last_error: str | None = None
    while True:
        client: APIClient | None = None
        try:
            registry_entry = er.async_get(hass).async_get(entity_id)
            entry = hass.config_entries.async_get_entry(registry_entry.config_entry_id) if registry_entry else None
            if entry is None or entry.domain != "esphome":
                return
            host = entry.data["host"]
            port = entry.data.get("port", 6053)
            psk = entry.data.get("noise_psk")
            stopped = asyncio.Event()

            async def on_stop(_expected: bool) -> None:
                stopped.set()

            client = APIClient(host, port, noise_psk=psk)
            await client.connect(on_stop=on_stop, login=True)
            infos, _ = await client.list_entities_services()
            receive_keys = {
                info.key for info in infos
                if isinstance(info, RadioFrequencyInfo)
                and info.capabilities & RadioFrequencyCapability.RECEIVER
            }
            if not receive_keys:
                _LOGGER.warning("Alpha RF proxy %s has no RF receiver entity", entity_id)
                return

            def on_receive(event) -> None:
                if receive_keys and event.key not in receive_keys:
                    return
                frame = decode_timings(event.timings)
                _LOGGER.debug("Alpha RF receive event on %s: %d timings, decoded=%s",
                              entity_id, len(event.timings), frame is not None)
                if frame is not None:
                    hass.async_create_task(engine.received(frame))

            unsubscribe = client.subscribe_infrared_rf_receive(on_receive)
            engine.set_receiver_connected(entity_id, True)
            last_error = None
            await stopped.wait()
            unsubscribe()
        except asyncio.CancelledError:
            raise
        except Exception as err:  # Connection errors are expected during proxy restarts.
            error_type = type(err).__name__
            if error_type != last_error:
                _LOGGER.warning("Alpha RF receive connection to %s unavailable (%s)", entity_id, error_type)
                last_error = error_type
        finally:
            engine.set_receiver_connected(entity_id, False)
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
        await asyncio.sleep(5)
