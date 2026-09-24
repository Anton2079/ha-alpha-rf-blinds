"""Persistent identity, grouping, and RF command scheduling."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from uuid import uuid4

from .protocol import Received, encode_bits, raw_timings

Save = Callable[[dict], Awaitable[None]]
Transmit = Callable[[str, list[int]], Awaitable[None]]
Available = Callable[[str], bool]


class AlphaEngine:
    """Own all channel and counter state for one Alpha installation."""

    def __init__(self, data: dict, save: Save, transmit: Transmit, available: Available) -> None:
        self.data = data
        self._save = save
        self._transmit = transmit
        self._available = available
        self._lock = asyncio.Lock()
        self._guard_seconds = 0.8  # Older ESPHome API versions acknowledge enqueue, not RF completion.
        self._listeners: list[Callable[[], None]] = []
        self._last_receive: dict[tuple[int, int, str, int], float] = {}
        self._connected_receivers: set[str] = set()
        self.last_frame: tuple[float, Received] | None = None
        self._learning_blind: str | None = None
        self._learning_timer: asyncio.TimerHandle | None = None
        self._learning_seconds = 180.0

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            self._listeners.remove(listener)

        return unsubscribe

    def _notify(self) -> None:
        for listener in tuple(self._listeners):
            listener()

    def blind(self, blind_id: str) -> dict:
        return next(blind for blind in self.data["blinds"] if blind["id"] == blind_id)

    def group(self, group_id: str) -> dict:
        return next(group for group in self.data["groups"] if group["id"] == group_id)

    def can_control(self, blind_id: str) -> bool:
        """A cover is usable if its preferred or fallback transmitter is online."""
        try:
            self._proxy(self.blind(blind_id))
        except RuntimeError:
            return False
        return True

    def remote_status(self, blind_id: str) -> str:
        if self._learning_blind == blind_id:
            return "listening" if self._connected_receivers else "receiver_unavailable"
        blind = self.blind(blind_id)
        return "learned" if blind.get("remote_address") is not None and blind.get("remote_channel") is not None else "not_learned"

    @property
    def receiver_connected(self) -> bool:
        """Whether at least one proxy has an active RF receive subscription."""
        return bool(self._connected_receivers)

    def set_receiver_connected(self, proxy: str, connected: bool) -> None:
        before = self.receiver_connected
        if connected:
            self._connected_receivers.add(proxy)
        else:
            self._connected_receivers.discard(proxy)
        if before != self.receiver_connected:
            self._notify()

    def arm_remote_learning(self, blind_id: str) -> None:
        """Listen for one decoded, single-channel Open from a handheld remote."""
        self.blind(blind_id)
        self.cancel_remote_learning()
        self._learning_blind = blind_id
        self._learning_timer = asyncio.get_running_loop().call_later(
            self._learning_seconds, self.cancel_remote_learning
        )
        self._notify()

    def cancel_remote_learning(self) -> None:
        if self._learning_timer is not None:
            self._learning_timer.cancel()
            self._learning_timer = None
        if self._learning_blind is not None:
            self._learning_blind = None
            self._notify()

    def _proxy(self, blind: dict) -> str:
        preferred = blind["preferred_proxy"]
        if self._available(preferred):
            return preferred
        for fallback in self.data["proxies"]:
            if fallback != preferred and self._available(fallback):
                return fallback
        raise RuntimeError(f"No available RF proxy for {blind['name']}")

    async def send(self, blind_ids: list[str], action: str) -> None:
        """Emit one frame for each distinct address/proxy pair."""
        if action not in ("open", "close", "stop"):
            raise ValueError("Unknown Alpha command")
        async with self._lock:
            selected = [self.blind(blind_id) for blind_id in dict.fromkeys(blind_ids)]
            if not selected:
                raise ValueError("Select at least one blind")
            partitions: dict[tuple[int, str], list[dict]] = defaultdict(list)
            for blind in selected:
                partitions[(blind["address"], self._proxy(blind))].append(blind)
            for (address, proxy), members in partitions.items():
                channel_map = sum(1 << (blind["channel"] - 1) for blind in members)
                counter = int(self.data["counters"].get(str(address), 0)) + 1
                self.data["counters"][str(address)] = counter
                await self._save(self.data)  # Reserve before an ambiguous RF send.
                timings = raw_timings(encode_bits(address, channel_map, action, counter))
                await self._transmit(proxy, timings)
                await asyncio.sleep(self._guard_seconds)
                for blind in members:
                    # Home Assistant's Open state also covers a partially open
                    # shade. A Stop has no position feedback, but a shade
                    # stopped during travel is no longer fully closed.
                    blind["state"] = "closed" if action == "close" else "open"
                await self._save(self.data)
                self._notify()

    async def pair(self, address: int, channel: int, proxy: str) -> None:
        """Pair + Hold as emitted by the recovered Bond RMS113 implementation."""
        if not 1 <= channel <= 16 or proxy not in self.data["proxies"] or not self._available(proxy):
            raise ValueError("Invalid channel or unavailable proxy")
        async with self._lock:
            if str(address) not in self.data["counters"]:
                raise ValueError("RF address has no reserved counter")
            if any(b["address"] == address and b["channel"] == channel for b in self.data["blinds"]):
                raise ValueError("Address/channel already used")
            for action in ("pair", "stop"):
                counter = int(self.data["counters"].get(str(address), 0)) + 1
                self.data["counters"][str(address)] = counter
                await self._save(self.data)
                await self._transmit(proxy, raw_timings(encode_bits(address, 1 << (channel - 1), action, counter)))
                await asyncio.sleep(self._guard_seconds)

    async def test_pair(self, address: int, channel: int, proxy: str) -> None:
        """Brief supervised Open/Stop test before registering a new blind."""
        async with self._lock:
            if str(address) not in self.data["counters"] or proxy not in self.data["proxies"] or not self._available(proxy):
                raise ValueError("RF identity or proxy unavailable")
            for action in ("open", "stop"):
                counter = int(self.data["counters"].get(str(address), 0)) + 1
                self.data["counters"][str(address)] = counter
                await self._save(self.data)
                await self._transmit(proxy, raw_timings(encode_bits(address, 1 << (channel - 1), action, counter)))
                await asyncio.sleep(self._guard_seconds)

    async def add_blind(self, name: str, address: int, channel: int, proxy: str) -> str:
        if not name.strip() or proxy not in self.data["proxies"] or not 1 <= channel <= 16:
            raise ValueError("Invalid blind settings")
        async with self._lock:
            if str(address) not in self.data["counters"]:
                raise ValueError("RF address has no reserved counter")
            if any(b["address"] == address and b["channel"] == channel for b in self.data["blinds"]):
                raise ValueError("Address/channel already used")
            blind_id = uuid4().hex
            blind = {"id": blind_id, "name": name.strip(), "address": address,
                     "channel": channel, "preferred_proxy": proxy, "state": "unknown",
                     "remote_address": None, "remote_channel": None}
            self.data["blinds"].append(blind)
            try:
                await self._save(self.data)
            except Exception:
                self.data["blinds"].remove(blind)
                raise
        self._notify()
        return blind_id

    async def add_group(self, name: str, blind_ids: list[str]) -> str:
        if not name.strip() or not blind_ids:
            raise ValueError("Group needs a name and blinds")
        members = list(dict.fromkeys(blind_ids))
        for blind_id in members:
            self.blind(blind_id)
        group_id = uuid4().hex
        self.data["groups"].append({"id": group_id, "name": name.strip(), "members": members})
        await self._save(self.data)
        self._notify()
        return group_id

    async def edit_group(self, group_id: str, name: str, blind_ids: list[str]) -> None:
        if not name.strip() or not blind_ids:
            raise ValueError("Group needs a name and blinds")
        members = list(dict.fromkeys(blind_ids))
        known = {blind["id"] for blind in self.data["blinds"]}
        if any(blind_id not in known for blind_id in members):
            raise ValueError("Unknown blind in group")
        group = self.group(group_id)
        group["name"] = name.strip()
        group["members"] = members
        await self._save(self.data)
        self._notify()

    async def delete_group(self, group_id: str) -> None:
        group = self.group(group_id)
        groups = self.data["groups"]
        groups.remove(group)
        try:
            await self._save(self.data)
        except Exception:
            groups.append(group)
            raise

    async def assign_remote(self, blind_id: str, address: int, channel: int) -> None:
        blind = self.blind(blind_id)
        blind["remote_address"] = address
        blind["remote_channel"] = channel
        await self._save(self.data)
        self._notify()

    async def received(self, frame: Received) -> None:
        """Apply only mapped physical-remote commands, once across proxies."""
        if frame.action not in ("open", "close", "stop"):
            return
        key = (frame.address, frame.channel_map, frame.action, frame.counter8)
        now = time.monotonic()
        if now - self._last_receive.get(key, -1e9) < 2:
            return
        self._last_receive = {k: t for k, t in self._last_receive.items() if now - t < 5}
        self._last_receive[key] = now
        self.last_frame = (now, frame)
        if self._learning_blind is not None and frame.action == "open" and frame.channel_map.bit_count() == 1:
            blind_id = self._learning_blind
            self.cancel_remote_learning()
            await self.assign_remote(blind_id, frame.address, frame.channel_map.bit_length())
        # A retained Bond Bridge can still advance the imported identity. Catch
        # nearby counters heard by either proxy; ignore our own transmitted echo.
        stored = self.data["counters"].get(str(frame.address))
        if stored is not None:
            advance = (frame.counter8 - (int(stored) & 0xFF)) & 0xFF
            if 0 < advance <= 16:
                async with self._lock:
                    current = int(self.data["counters"][str(frame.address)])
                    advance = (frame.counter8 - (current & 0xFF)) & 0xFF
                    if 0 < advance <= 16:
                        self.data["counters"][str(frame.address)] = current + advance
                        await self._save(self.data)
        changed = False
        for blind in self.data["blinds"]:
            channel = blind.get("remote_channel")
            if blind.get("remote_address") == frame.address and channel and frame.channel_map & (1 << (channel - 1)):
                blind["state"] = "closed" if frame.action == "close" else "open"
                changed = True
        if changed:
            await self._save(self.data)
            self._notify()
