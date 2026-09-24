"""RMS113 identity allocation and import validation."""

from __future__ import annotations

import secrets
from uuid import uuid4


def new_address(used: set[int]) -> int:
    """Choose an unused nonzero controller address without predictable reuse."""
    if len({value for value in used if 1 <= value <= 0xFFFF}) >= 0xFFFF:
        raise ValueError("No RF addresses remain")
    while (address := secrets.randbelow(0xFFFF) + 1) in used:
        pass
    return address


def next_channel(blinds: list[dict], address: int) -> int:
    used = {int(blind["channel"]) for blind in blinds if int(blind["address"]) == address}
    return next((channel for channel in range(1, 17) if channel not in used), 0)


def validate_candidates(candidates: list[dict], selected_ids: list[str], existing: list[dict]) -> list[dict]:
    """Reject ambiguous or duplicate Bond address/channel assignments."""
    by_id = {candidate["bond_id"]: candidate for candidate in candidates}
    if not selected_ids or len(selected_ids) != len(set(selected_ids)):
        raise ValueError("Select at least one distinct RMS113 blind")
    if any(device_id not in by_id for device_id in selected_ids):
        raise ValueError("Unknown Bond device")
    selected = [by_id[device_id] for device_id in selected_ids]
    occupied = {(int(blind["address"]), int(blind["channel"])) for blind in existing}
    for blind in selected:
        address, channel, counter = (int(blind[key]) for key in ("address", "channel", "counter"))
        if not 0 <= address <= 0xFFFF or not 1 <= channel <= 16 or counter < 0:
            raise ValueError("Invalid Bond RF identity")
        key = (address, channel)
        if key in occupied:
            raise ValueError("Duplicate Bond address/channel")
        occupied.add(key)
    return selected


def imported_data(selected: list[dict], proxy: str, existing: dict | None = None) -> dict:
    """Build data without storing a Bond token or changing existing IDs."""
    data = existing if existing is not None else {"proxies": [proxy], "blinds": [], "groups": [], "counters": {}}
    if proxy not in data["proxies"]:
        raise ValueError("Unknown RF proxy")
    for candidate in selected:
        address = int(candidate["address"])
        data["blinds"].append({
            "id": uuid4().hex, "name": candidate["name"], "address": address,
            "channel": int(candidate["channel"]), "preferred_proxy": proxy,
            "state": "unknown", "remote_address": None, "remote_channel": None,
        })
        key = str(address)
        data["counters"][key] = max(int(data["counters"].get(key, 0)), int(candidate["counter"]))
    return data
