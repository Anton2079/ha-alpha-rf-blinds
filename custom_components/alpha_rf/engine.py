"""Persistent identity, grouping, and RF command scheduling."""

from __future__ import annotations

import asyncio
import math
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from uuid import uuid4

from .protocol import Received, encode_bits, raw_timings

Save = Callable[[dict], Awaitable[None]]
Transmit = Callable[[str, list[int]], Awaitable[None]]
Available = Callable[[str], bool]
_LOGGER = logging.getLogger(__name__)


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
        self._motions: dict[str, dict] = {}
        self._motion_wakeup = asyncio.Event()
        self._motion_worker: asyncio.Task | None = None
        self._recovered_motion = False
        for blind in self.data["blinds"]:
            if blind.get("motion_active"):
                blind["position"] = None
                blind["position_confidence"] = "unknown"
                blind["motion_active"] = False
                self._recovered_motion = True
            elif blind.get("remote_address") is not None and blind.get("position") is not None:
                # A handheld command could have been missed while HA was offline.
                blind["position_confidence"] = "uncertain"
                self._recovered_motion = True

    async def recover_after_restart(self) -> None:
        if self._recovered_motion:
            await self._save(self.data)

    async def shutdown(self) -> None:
        if self._motion_worker is not None:
            self._motion_worker.cancel()
            await asyncio.gather(self._motion_worker, return_exceptions=True)

    def calibrated(self, blind_id: str) -> bool:
        blind = self.blind(blind_id)
        return all(isinstance(blind.get(key), (int, float)) and blind[key] > 0
                   for key in ("travel_open", "travel_close"))

    def position(self, blind_id: str) -> int | None:
        blind = self.blind(blind_id)
        motion = self._motions.get(blind_id)
        if motion and motion["start_position"] is None:
            return None
        if motion:
            travel = blind.get("travel_open" if motion["direction"] == "open" else "travel_close")
            if travel:
                change = (time.monotonic() - motion["started"]) * 100 / travel
                value = motion["start_position"] + (change if motion["direction"] == "open" else -change)
                return round(max(0, min(100, value)))
        value = blind.get("position")
        return round(value) if value is not None else None

    def position_confidence(self, blind_id: str) -> str:
        return self.blind(blind_id).get("position_confidence", "unknown")

    def motion_direction(self, blind_id: str) -> str | None:
        motion = self._motions.get(blind_id)
        return motion["direction"] if motion else None

    def group_position(self, group_id: str) -> int | None:
        members = self.group(group_id)["members"]
        if not members or any(not self.calibrated(blind_id) for blind_id in members):
            return None
        positions = [self.position(blind_id) for blind_id in members]
        if any(position is None for position in positions):
            return None
        return round(sum(positions) / len(positions)) if max(positions) - min(positions) <= 5 else None

    async def set_calibration(self, blind_id: str, direction: str, seconds: float) -> None:
        if direction not in ("open", "close") or not 2 <= seconds <= 300 or not math.isfinite(seconds):
            raise ValueError("Travel time must be between 2 and 300 seconds")
        async with self._lock:
            self.blind(blind_id)[f"travel_{direction}"] = round(seconds, 2)
            await self._save(self.data)
        self._notify()

    async def confirm_endpoint(self, blind_id: str, position: int) -> None:
        if position not in (0, 100):
            raise ValueError("Endpoint must be 0 or 100")
        async with self._lock:
            self._motions.pop(blind_id, None)
            self._motion_wakeup.set()
            blind = self.blind(blind_id)
            blind["position"] = position
            blind["position_confidence"] = "estimated"
            blind["motion_active"] = False
            blind["state"] = "closed" if position == 0 else "open"
            await self._save(self.data)
        self._notify()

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

    @staticmethod
    def _rf_action(blind: dict, action: str) -> str:
        if blind.get("reverse_direction") and action in ("open", "close"):
            return "close" if action == "open" else "open"
        return action

    async def set_blind_direction(self, blind_id: str, *, sideways: bool, reverse: bool) -> None:
        """Set display and RF direction without changing the blind's identity."""
        async with self._lock:
            blind = self.blind(blind_id)
            if blind_id in self._motions:
                raise ValueError("Stop the blind before changing its direction")
            if blind.get("reverse_direction", False) != reverse:
                # Old end points and travel times describe the opposite motion.
                for key in ("travel_open", "travel_close", "position"):
                    blind.pop(key, None)
                blind["position_confidence"] = "unknown"
                blind["state"] = "unknown"
            blind["sideways"] = sideways
            blind["reverse_direction"] = reverse
            await self._save(self.data)
        self._notify()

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
            if before and not self.receiver_connected:
                asyncio.get_running_loop().create_task(self._mark_remote_positions_uncertain())
            self._notify()

    async def _mark_remote_positions_uncertain(self) -> None:
        async with self._lock:
            for blind in self.data["blinds"]:
                if blind.get("remote_address") is not None and blind.get("position") is not None:
                    blind["position_confidence"] = "uncertain"
            await self._save(self.data)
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

    async def _emit_locked(self, address: int, proxy: str, members: list[dict], action: str,
                           *, moving: bool = False) -> float:
        channel_map = sum(1 << (blind["channel"] - 1) for blind in members)
        counter = int(self.data["counters"].get(str(address), 0)) + 1
        self.data["counters"][str(address)] = counter
        if moving:
            for blind in members:
                blind["motion_active"] = True
        await self._save(self.data)
        try:
            await self._transmit(proxy, raw_timings(encode_bits(address, channel_map, action, counter)))
        except Exception:
            if moving:
                for blind in members:
                    blind["motion_active"] = False
                    blind["position"] = None
                    blind["position_confidence"] = "unknown"
                    self._motions.pop(blind["id"], None)
                await self._save(self.data)
                self._notify()
            raise
        transmitted_at = time.monotonic()
        await asyncio.sleep(self._guard_seconds)
        return transmitted_at

    def _start_motion(self, blind: dict, direction: str, target: int, *,
                      start_position: int | None, home_target: int | None = None,
                      started_at: float | None = None) -> None:
        start = start_position
        if home_target is not None or blind.get("position_confidence") == "uncertain":
            start = None
        travel = blind["travel_open" if direction == "open" else "travel_close"]
        distance = 100 if start is None else abs(target - start)
        duration = travel * distance / 100
        stop_required = home_target is None and target not in (0, 100)
        started = started_at if started_at is not None else time.monotonic()
        deadline = started + duration + (0 if stop_required else 1.0)
        self._motions[blind["id"]] = {
            "direction": direction, "start_position": start, "started": started,
            "deadline": deadline, "target": target, "stop_required": stop_required,
            "home_target": home_target,
        }
        if start is None:
            blind["position"] = None
            blind["position_confidence"] = "unknown"
        blind["motion_active"] = True
        blind["state"] = "open"
        self._ensure_motion_worker()
        self._motion_wakeup.set()

    def _ensure_motion_worker(self) -> None:
        if self._motion_worker is None or self._motion_worker.done():
            self._motion_worker = asyncio.create_task(self._run_motion_worker())

    async def send(self, blind_ids: list[str], action: str) -> None:
        """Emit one frame for each distinct address/proxy pair."""
        if action not in ("open", "close", "stop"):
            raise ValueError("Unknown Alpha command")
        async with self._lock:
            selected = [self.blind(blind_id) for blind_id in dict.fromkeys(blind_ids)]
            if not selected:
                raise ValueError("Select at least one blind")
            partitions: dict[tuple[int, str, str], list[dict]] = defaultdict(list)
            for blind in selected:
                partitions[(blind["address"], self._proxy(blind), self._rf_action(blind, action))].append(blind)
            for (address, proxy, rf_action), members in partitions.items():
                previous_positions = {blind["id"]: self.position(blind["id"]) for blind in members}
                started_at = await self._emit_locked(address, proxy, members, rf_action,
                                                     moving=action != "stop" and any(
                                                         self.calibrated(blind["id"]) for blind in members))
                for blind in members:
                    if action == "stop":
                        estimate = previous_positions[blind["id"]]
                        self._motions.pop(blind["id"], None)
                        blind["motion_active"] = False
                        blind["position"] = estimate
                        blind["state"] = "closed" if estimate == 0 else "open"
                    elif self.calibrated(blind["id"]):
                        blind["position"] = previous_positions[blind["id"]]
                        self._motions.pop(blind["id"], None)
                        self._start_motion(blind, action, 100 if action == "open" else 0,
                                           start_position=previous_positions[blind["id"]],
                                           started_at=started_at)
                    else:
                        self._motions.pop(blind["id"], None)
                        blind["motion_active"] = False
                        blind["position"] = None
                        blind["position_confidence"] = "unknown"
                        blind["state"] = "closed" if action == "close" else "open"
                await self._save(self.data)
                self._notify()

    async def set_position(self, blind_ids: list[str], target: int) -> None:
        """Move calibrated blinds to a requested estimated opening percentage."""
        if isinstance(target, bool) or not isinstance(target, int) or not 0 <= target <= 100:
            raise ValueError("Position must be from 0 to 100")
        async with self._lock:
            selected = [self.blind(blind_id) for blind_id in dict.fromkeys(blind_ids)]
            if not selected or any(not self.calibrated(blind["id"]) for blind in selected):
                raise ValueError("Select calibrated Alpha blinds")
            starts = []
            stops: dict[tuple[int, str], list[dict]] = defaultdict(list)
            for blind in selected:
                proxy = self._proxy(blind)
                current = self.position(blind["id"])
                uncertain = blind.get("position_confidence") == "uncertain"
                if current is None or uncertain:
                    if target == 0:
                        starts.append((blind, proxy, "close", 0, None))
                    else:
                        starts.append((blind, proxy, "close", 0, target))
                elif current == target and blind["id"] in self._motions:
                    stops[(blind["address"], proxy)].append(blind)
                elif current != target:
                    starts.append((blind, proxy, "open" if target > current else "close", target, None))
            for (address, proxy), members in stops.items():
                previous_positions = {blind["id"]: self.position(blind["id"]) for blind in members}
                await self._emit_locked(address, proxy, members, "stop")
                for blind in members:
                    blind["position"] = previous_positions[blind["id"]]
                    blind["motion_active"] = False
                    blind["state"] = "closed" if blind["position"] == 0 else "open"
                    self._motions.pop(blind["id"], None)
                await self._save(self.data)
                self._notify()
            await self._schedule_starts_locked(starts)

    async def _schedule_starts_locked(self, starts: list[tuple[dict, str, str, int, int | None]]) -> None:
        partitions: dict[tuple[int, str, str], list[tuple[dict, str, int, int | None]]] = defaultdict(list)
        for blind, proxy, direction, target, home_target in starts:
            partitions[(blind["address"], proxy, self._rf_action(blind, direction))].append(
                (blind, direction, target, home_target))
        for (address, proxy, rf_action), rows in partitions.items():
            previous_positions = {blind["id"]: self.position(blind["id"])
                                  for blind, _, _, _ in rows}
            started_at = await self._emit_locked(address, proxy, [row[0] for row in rows],
                                                 rf_action, moving=True)
            for blind, direction, target, home_target in rows:
                blind["position"] = previous_positions[blind["id"]]
                self._motions.pop(blind["id"], None)
                self._start_motion(blind, direction, target, home_target=home_target,
                                   start_position=previous_positions[blind["id"]],
                                   started_at=started_at)
            await self._save(self.data)
            self._notify()

    async def _run_motion_worker(self) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                due = [(blind_id, motion) for blind_id, motion in self._motions.items()
                       if motion["deadline"] <= now + 0.12]
                if due:
                    await self._finish_due_locked(due)
                deadlines = [motion["deadline"] for motion in self._motions.values()]
                timeout = min(1.0, max(0.01, min(deadlines) - time.monotonic())) if deadlines else None
            self._notify()
            self._motion_wakeup.clear()
            try:
                if timeout is None:
                    await self._motion_wakeup.wait()
                else:
                    await asyncio.wait_for(self._motion_wakeup.wait(), timeout)
            except TimeoutError:
                pass

    async def _finish_due_locked(self, due: list[tuple[str, dict]]) -> None:
        stops: dict[tuple[int, str], list[dict]] = defaultdict(list)
        home_starts = []
        for blind_id, motion in due:
            if self._motions.get(blind_id) is not motion:
                continue
            blind = self.blind(blind_id)
            if motion["stop_required"]:
                try:
                    proxy = self._proxy(blind)
                except RuntimeError:
                    _LOGGER.warning("RF proxy unavailable when a timed Alpha blind Stop was due")
                    blind["position"] = None
                    blind["position_confidence"] = "unknown"
                    blind["motion_active"] = False
                    self._motions.pop(blind_id, None)
                    continue
                stops[(blind["address"], proxy)].append(blind)
            else:
                self._motions.pop(blind_id, None)
                blind["position"] = motion["target"]
                if blind.get("position_confidence") != "uncertain":
                    blind["position_confidence"] = "estimated"
                blind["motion_active"] = False
                blind["state"] = "closed" if motion["target"] == 0 else "open"
                if motion["home_target"] is not None and motion["home_target"] > 0:
                    try:
                        home_starts.append((blind, self._proxy(blind), "open", motion["home_target"], None))
                    except RuntimeError:
                        blind["position_confidence"] = "uncertain"
        for (address, proxy), members in stops.items():
            try:
                await self._emit_locked(address, proxy, members, "stop")
            except Exception:
                _LOGGER.exception("Could not stop Alpha RF position movement")
                for blind in members:
                    blind["position"] = None
                    blind["position_confidence"] = "unknown"
                    blind["motion_active"] = False
                    self._motions.pop(blind["id"], None)
            else:
                for blind in members:
                    motion = self._motions.pop(blind["id"], None)
                    if motion is not None:
                        blind["position"] = motion["target"]
                        if blind.get("position_confidence") != "uncertain":
                            blind["position_confidence"] = "estimated"
                        blind["motion_active"] = False
                        blind["state"] = "closed" if motion["target"] == 0 else "open"
        await self._save(self.data)
        if home_starts:
            try:
                await self._schedule_starts_locked(home_starts)
            except Exception:
                _LOGGER.exception("Could not continue Alpha RF position movement after homing")
                for blind, _, _, _, _ in home_starts:
                    blind["position_confidence"] = "uncertain"
                await self._save(self.data)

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
        async with self._lock:
            for blind in self.data["blinds"]:
                channel = blind.get("remote_channel")
                if blind.get("remote_address") != frame.address or not channel or not frame.channel_map & (1 << (channel - 1)):
                    continue
                changed = True
                action = self._rf_action(blind, frame.action)
                if action == "stop":
                    estimate = self.position(blind["id"])
                    self._motions.pop(blind["id"], None)
                    blind["position"] = estimate
                    blind["motion_active"] = False
                    blind["state"] = "closed" if estimate == 0 else "open"
                elif self.calibrated(blind["id"]):
                    blind["position"] = self.position(blind["id"])
                    self._motions.pop(blind["id"], None)
                    self._start_motion(blind, action, 100 if action == "open" else 0,
                                       start_position=blind["position"])
                else:
                    blind["position"] = None
                    blind["position_confidence"] = "unknown"
                    blind["state"] = "closed" if action == "close" else "open"
            if changed:
                await self._save(self.data)
        if changed:
            self._notify()
