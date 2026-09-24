"""Discover RMS113 blinds on a Bond Bridge without retaining credentials."""

from __future__ import annotations

from homeassistant.helpers.aiohttp_client import async_get_clientsession

async def discover_bond(hass, host: str, token: str) -> list[dict]:
    """Return device labels and RF identity data for selection."""
    host = host.strip().removeprefix("http://").rstrip("/")
    if not host or "/" in host or "@" in host or "?" in host or "#" in host:
        raise ValueError("Enter the local Bond host or IP address")
    base = f"http://{host}/v2"
    session = async_get_clientsession(hass)

    async def get(path: str) -> dict:
        async with session.get(base + path, headers={"BOND-Token": token}, timeout=8) as response:
            response.raise_for_status()
            return await response.json()

    index = await get("/devices")
    found = []
    for device_id in index:
        if device_id in ("_", "__") or not isinstance(device_id, str) or not device_id.isalnum():
            continue
        device = await get(f"/devices/{device_id}")
        if device.get("template") != "RMS113":
            continue
        properties = await get(f"/devices/{device_id}/properties")
        state = await get(f"/devices/{device_id}/state")
        found.append({
            "bond_id": device_id, "name": str(device.get("name") or f"Bond {device_id}"),
            "address": int(properties["addr"]), "channel": int(properties["chan"]),
            "counter": int(state["counter"]),
        })
    return found
