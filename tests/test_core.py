"""Tests that run without a Home Assistant installation or live RF hardware."""

import asyncio
import copy
import importlib
import sys
import time
import types
import unittest
from unittest.mock import patch
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "custom_components" / "alpha_rf"
root = types.ModuleType("alpha_rf")
root.__path__ = [str(PACKAGE)]
sys.modules.setdefault("alpha_rf", root)
protocol = importlib.import_module("alpha_rf.protocol")
engine_module = importlib.import_module("alpha_rf.engine")
identity = importlib.import_module("alpha_rf.identity")


class IdentityTests(unittest.TestCase):
    def test_bond_selection_keeps_multiple_addresses_and_largest_counter(self):
        candidates = [
            {"bond_id": "one", "name": "Kitchen", "address": 23100, "channel": 1, "counter": 17},
            {"bond_id": "two", "name": "Door", "address": 23100, "channel": 2, "counter": 20},
            {"bond_id": "three", "name": "Front", "address": 27437, "channel": 1, "counter": 7},
        ]
        selected = identity.validate_candidates(candidates, ["one", "two", "three"], [])
        data = identity.imported_data(selected, "living")
        self.assertEqual([b["name"] for b in data["blinds"]], ["Kitchen", "Door", "Front"])
        self.assertEqual(data["counters"], {"23100": 20, "27437": 7})
        self.assertEqual(identity.next_channel(data["blinds"], 23100), 3)
        self.assertEqual(identity.next_channel(data["blinds"], 27437), 2)

    def test_bond_import_rejects_ambiguous_or_existing_channels(self):
        candidates = [
            {"bond_id": "a", "name": "A", "address": 23100, "channel": 1, "counter": 1},
            {"bond_id": "b", "name": "B", "address": 23100, "channel": 1, "counter": 2},
        ]
        with self.assertRaises(ValueError):
            identity.validate_candidates(candidates, ["a", "b"], [])
        with self.assertRaises(ValueError):
            identity.validate_candidates(candidates, ["a"], [{"address": 23100, "channel": 1}])
        with self.assertRaises(ValueError):
            identity.validate_candidates(candidates, [], [])

    def test_import_preserves_existing_blind_and_counter(self):
        existing = {"proxies": ["living"], "blinds": [{"id": "stable", "name": "Old", "address": 23100, "channel": 1}],
                    "groups": [{"id": "group", "members": ["stable"]}], "counters": {"23100": 200}}
        candidate = {"bond_id": "new", "name": "New", "address": 23100, "channel": 2, "counter": 150}
        updated = identity.imported_data([candidate], "living", copy.deepcopy(existing))
        self.assertEqual(updated["blinds"][0]["id"], "stable")
        self.assertEqual(updated["groups"], existing["groups"])
        self.assertEqual(updated["counters"]["23100"], 200)
        self.assertEqual(len(existing["blinds"]), 1)

    def test_new_address_avoids_existing(self):
        with patch.object(identity.secrets, "randbelow", side_effect=[23099, 27436]):
            self.assertEqual(identity.new_address({23100}), 27437)

    def test_all_channels_full(self):
        blinds = [{"address": 23100, "channel": channel} for channel in range(1, 17)]
        self.assertEqual(identity.next_channel(blinds, 23100), 0)
        self.assertEqual(identity.next_channel(blinds, 27437), 1)


class ProtocolTests(unittest.TestCase):
    def test_synthetic_group_frames(self):
        opened = protocol.raw_timings(protocol.encode_bits(23100, 15, "open", 91))
        closed = protocol.raw_timings(protocol.encode_bits(23100, 15, "close", 92))
        self.assertEqual(len(opened), 860)
        self.assertEqual(len(closed), 891)
        self.assertEqual(protocol.decode_timings(opened), protocol.Received(23100, 15, "open", 91 & 255))
        self.assertEqual(protocol.decode_timings(closed), protocol.Received(23100, 15, "close", 92 & 255))

    def test_single_channel_and_clipped_preamble(self):
        bits = protocol.encode_bits(23100, 1, "stop", 255)
        self.assertEqual(protocol.decode_bits(bits[300:]), protocol.Received(23100, 1, "stop", 255))
        self.assertEqual(protocol.decode_bits(protocol.encode_bits(23100, 1, "open", 256)).counter8, 0)
        shortened = [round(duration * 0.95) for duration in protocol.raw_timings(bits)]
        self.assertEqual(protocol.decode_timings(shortened), protocol.Received(23100, 1, "stop", 255))
        self.assertEqual(protocol.decode_timings([-duration for duration in shortened]),
                         protocol.Received(23100, 1, "stop", 255))

    def test_handheld_remote_nonzero_header_byte(self):
        counter = 23
        data = ["00000000", "00000000", "10100101", "01111100",
                "00011110", "10000001", "00000001", "00000000"]
        data[1] = protocol._xor(protocol._xor(protocol._bits(counter, 8), data[2]), data[5])
        data[0] = protocol._crc(data)
        for index in range(2, 8):
            data[index] = protocol._xor(data[index], data[0])
        reversed_bytes = "".join(reversed(data))
        inverted = "".join("0" if bit == "1" else "1" for bit in reversed_bytes)
        encoded = "".join("10" if bit == "0" else "01" for bit in "0" + inverted)
        bits = protocol.PREAMBLE + protocol.GAP.join([encoded] * 4)
        expected = protocol.Received(31774, 1, "open", counter)
        self.assertEqual(protocol.decode_bits(bits), expected)
        self.assertEqual(protocol.decode_timings(protocol.raw_timings(bits)), expected)

    def test_reject_corruption(self):
        self.assertIsNone(protocol.decode_bits("1" * 130))


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved = []
        self.sent = []
        self.available = {"living", "front"}
        blinds = [
            {"id": str(n), "name": f"Blind {n}", "address": 23100, "channel": n,
             "preferred_proxy": "living" if n < 4 else "front", "state": "unknown",
             "remote_address": None, "remote_channel": None}
            for n in range(1, 5)
        ]
        data = {"proxies": ["living", "front"], "blinds": blinds, "groups": [], "counters": {"23100": 90}}

        async def save(value):
            self.saved.append((value["counters"]["23100"], [b["state"] for b in value["blinds"]]))

        async def transmit(proxy, timings):
            self.sent.append((proxy, protocol.decode_timings(timings), self.saved[-1][0]))

        self.engine = engine_module.AlphaEngine(data, save, transmit, lambda proxy: proxy in self.available)
        self.engine._guard_seconds = 0

    async def asyncTearDown(self):
        await self.engine.shutdown()

    def calibrate(self, *blind_ids, position=0, opening=10, closing=20):
        for blind_id in blind_ids:
            blind = self.engine.blind(blind_id)
            blind.update(travel_open=opening, travel_close=closing, position=position,
                         position_confidence="estimated", state="closed" if position == 0 else "open")

    async def finish_due(self, *blind_ids):
        async with self.engine._lock:
            due = [(blind_id, self.engine._motions[blind_id]) for blind_id in blind_ids]
            await self.engine._finish_due_locked(due)

    async def test_calibration_and_intermediate_position(self):
        self.assertFalse(self.engine.calibrated("1"))
        await self.engine.set_calibration("1", "open", 10)
        await self.engine.set_calibration("1", "close", 20)
        self.assertTrue(self.engine.calibrated("1"))
        await self.engine.confirm_endpoint("1", 0)
        await self.engine.set_position(["1"], 40)
        self.assertEqual([f.action for _, f, _ in self.sent], ["open"])
        self.assertAlmostEqual(self.engine._motions["1"]["deadline"] - time.monotonic(), 4, delta=0.3)
        await self.finish_due("1")
        self.assertEqual([f.action for _, f, _ in self.sent], ["open", "stop"])
        self.assertEqual(self.engine.position("1"), 40)
        self.assertFalse(self.engine.blind("1")["motion_active"])

    async def test_unknown_position_homes_then_moves_and_endpoints_do_not_stop(self):
        self.calibrate("1")
        self.engine.blind("1")["position"] = None
        await self.engine.set_position(["1"], 30)
        self.assertIsNone(self.engine.position("1"))
        self.assertEqual(self.engine._motions["1"]["home_target"], 30)
        await self.finish_due("1")
        self.assertEqual([f.action for _, f, _ in self.sent], ["close", "open"])
        self.assertEqual(self.engine._motions["1"]["target"], 30)
        await self.finish_due("1")
        self.assertEqual(self.engine.position("1"), 30)
        await self.engine.set_position(["1"], 100)
        await self.finish_due("1")
        self.assertEqual(self.engine.position("1"), 100)
        self.assertEqual([f.action for _, f, _ in self.sent], ["close", "open", "stop", "open"])
        await self.engine.set_position(["1"], 0)
        self.assertAlmostEqual(self.engine._motions["1"]["deadline"] - time.monotonic(), 21, delta=0.3)
        await self.finish_due("1")
        self.assertEqual(self.engine.position("1"), 0)

    async def test_group_starts_together_and_stops_at_distinct_deadlines(self):
        self.calibrate("1", "2", opening=10)
        self.engine.blind("2")["travel_open"] = 20
        await self.engine.set_position(["1", "2"], 50)
        self.assertEqual([(f.action, f.channel_map) for _, f, _ in self.sent], [("open", 3)])
        await self.finish_due("1")
        await self.finish_due("2")
        self.assertEqual([(f.action, f.channel_map) for _, f, _ in self.sent],
                         [("open", 3), ("stop", 1), ("stop", 2)])
        self.assertEqual([counter for _, _, counter in self.sent], [91, 92, 93])

    async def test_group_coalesces_matching_stop_and_uses_proxy_partition(self):
        self.calibrate("1", "2", "4")
        await self.engine.set_position(["1", "2", "4"], 50)
        self.assertEqual([(proxy, frame.channel_map) for proxy, frame, _ in self.sent],
                         [("living", 3), ("front", 8)])
        await self.finish_due("1", "2", "4")
        self.assertEqual([(frame.action, frame.channel_map) for _, frame, _ in self.sent[2:]],
                         [("stop", 3), ("stop", 8)])
        self.assertEqual(len({counter for _, _, counter in self.sent}), 4)

    async def test_mixed_group_directions_and_simultaneous_requests_use_unique_counters(self):
        self.calibrate("1", position=0)
        self.calibrate("2", position=100)
        await self.engine.set_position(["1", "2"], 50)
        self.assertEqual([(frame.action, frame.channel_map) for _, frame, _ in self.sent],
                         [("open", 1), ("close", 2)])
        await self.finish_due("1", "2")
        self.assertEqual([(frame.action, frame.channel_map) for _, frame, _ in self.sent[2:]],
                         [("stop", 3)])
        self.assertEqual([counter for _, _, counter in self.sent], [91, 92, 93])
        await asyncio.gather(self.engine.set_position(["1"], 75),
                             self.engine.set_position(["2"], 25))
        self.assertEqual(len({counter for _, _, counter in self.sent}), len(self.sent))

    async def test_sideways_display_is_independent_of_rf_reversal(self):
        self.calibrate("1", position=40)
        await self.engine.set_blind_direction("1", sideways=True, reverse=False)
        blind = self.engine.blind("1")
        self.assertTrue(blind["sideways"])
        self.assertFalse(blind["reverse_direction"])
        self.assertTrue(self.engine.calibrated("1"))
        self.assertEqual(self.engine.position("1"), 40)
        await self.engine.send(["1"], "open")
        self.assertEqual(self.sent[-1][1].action, "open")
        with self.assertRaises(ValueError):
            await self.engine.set_blind_direction("1", sideways=True, reverse=True)
        self.assertFalse(blind["reverse_direction"])

    async def test_reversed_blind_splits_group_packets_and_resets_calibration(self):
        self.calibrate("1", position=50)
        await self.engine.set_blind_direction("1", sideways=True, reverse=True)
        blind = self.engine.blind("1")
        self.assertFalse(self.engine.calibrated("1"))
        self.assertIsNone(self.engine.position("1"))
        self.assertEqual(blind["state"], "unknown")
        await self.engine.send(["1", "2"], "open")
        self.assertEqual([(frame.action, frame.channel_map) for _, frame, _ in self.sent],
                         [("close", 1), ("open", 2)])
        self.assertEqual([counter for _, _, counter in self.sent], [91, 92])
        self.assertEqual(blind["state"], "open")

    async def test_reversed_percentage_and_remote_use_logical_direction(self):
        await self.engine.set_blind_direction("1", sideways=True, reverse=True)
        self.calibrate("1", position=0)
        await self.engine.set_position(["1"], 50)
        self.assertEqual(self.sent[-1][1].action, "close")
        self.assertEqual(self.engine.motion_direction("1"), "open")
        await self.finish_due("1")
        self.assertEqual(self.sent[-1][1].action, "stop")
        self.assertEqual(self.engine.position("1"), 50)
        await self.engine.assign_remote("1", 31774, 1)
        await self.engine.received(protocol.Received(31774, 1, "open", 1))
        self.assertEqual(self.engine.motion_direction("1"), "close")
        await self.engine.received(protocol.Received(31774, 1, "stop", 2))
        self.assertIsNone(self.engine.motion_direction("1"))

    async def test_requesting_current_moving_position_sends_stop(self):
        self.calibrate("1")
        await self.engine.set_position(["1"], 50)
        current = self.engine.position("1")
        await self.engine.set_position(["1"], current)
        self.assertEqual([frame.action for _, frame, _ in self.sent], ["open", "stop"])
        self.assertNotIn("1", self.engine._motions)

    async def test_settled_position_survives_restart(self):
        self.calibrate("1", position=42)
        restarted = engine_module.AlphaEngine(self.engine.data, self.engine._save,
                                              self.engine._transmit, self.engine._available)
        self.assertEqual(restarted.position("1"), 42)
        self.assertEqual(restarted.position_confidence("1"), "estimated")
        self.engine.blind("1")["remote_address"] = 31774
        mapped = engine_module.AlphaEngine(self.engine.data, self.engine._save,
                                           self.engine._transmit, self.engine._available)
        self.assertEqual(mapped.position("1"), 42)
        self.assertEqual(mapped.position_confidence("1"), "uncertain")

    async def test_group_percentage_requires_calibration_and_five_point_agreement(self):
        group_id = await self.engine.add_group("Nearby", ["1", "2"])
        self.calibrate("1", position=50)
        self.assertIsNone(self.engine.group_position(group_id))
        self.calibrate("2", position=55)
        self.assertEqual(self.engine.group_position(group_id), 52)
        self.engine.blind("2")["position"] = 56
        self.assertIsNone(self.engine.group_position(group_id))
        self.engine.blind("2")["position"] = None
        self.assertIsNone(self.engine.group_position(group_id))

    async def test_stop_cancels_timed_move_and_restart_marks_interrupted_unknown(self):
        self.calibrate("1")
        await self.engine.set_position(["1"], 50)
        await self.engine.send(["1"], "stop")
        self.assertNotIn("1", self.engine._motions)
        self.assertEqual(self.sent[-1][1].action, "stop")
        await self.engine.set_position(["1"], 75)
        restarted = engine_module.AlphaEngine(self.engine.data, self.engine._save,
                                              self.engine._transmit, self.engine._available)
        self.assertIsNone(restarted.position("1"))
        self.assertEqual(restarted.position_confidence("1"), "unknown")
        await restarted.recover_after_restart()

    async def test_remote_movement_and_receiver_outage_marks_estimate_uncertain(self):
        self.calibrate("1")
        await self.engine.assign_remote("1", 31774, 1)
        await self.engine.received(protocol.Received(31774, 1, "open", 1))
        self.assertEqual(self.engine.motion_direction("1"), "open")
        await self.engine.received(protocol.Received(31774, 1, "stop", 2))
        self.assertIsNone(self.engine.motion_direction("1"))
        self.engine.set_receiver_connected("living", True)
        self.engine.set_receiver_connected("living", False)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(self.engine.position_confidence("1"), "uncertain")
        await self.engine.set_position(["1"], 20)
        self.assertIsNone(self.engine.position("1"))

    async def test_unavailable_proxy_rejects_start_without_counter_and_failed_stop_does_not_retry(self):
        self.calibrate("1")
        self.available.clear()
        with self.assertRaises(RuntimeError):
            await self.engine.set_position(["1"], 50)
        self.assertEqual(self.engine.data["counters"]["23100"], 90)
        self.available.add("living")
        await self.engine.set_position(["1"], 50)
        self.available.clear()
        await self.finish_due("1")
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(self.engine.position("1"))

    async def test_uncalibrated_rejects_percentage_without_transmission(self):
        with self.assertRaises(ValueError):
            await self.engine.set_position(["1"], 50)
        self.assertFalse(self.sent)

    async def test_grouping_and_pre_send_counter_reservation(self):
        await self.engine.send(["1", "2", "3", "3", "4"], "open")
        self.assertEqual([(p, f.channel_map, c) for p, f, c in self.sent],
                         [("living", 7, 91), ("front", 8, 92)])
        self.assertEqual(self.engine.data["counters"]["23100"], 92)

    async def test_nonadjacent_selection_is_one_channel_map(self):
        group_id = await self.engine.add_group("Odd blinds", ["1", "3"])
        await self.engine.send(self.engine.group(group_id)["members"], "stop")
        self.assertEqual([(p, frame.channel_map) for p, frame, _ in self.sent],
                         [("living", 5)])
        self.assertEqual([self.engine.blind(blind_id)["state"] for blind_id in ("1", "3")],
                         ["open", "open"])

    async def test_edit_group_preserves_identity_and_changes_members(self):
        group_id = await self.engine.add_group("Original", ["1", "2"])
        await self.engine.edit_group(group_id, " Updated ", ["2", "4", "2"])
        self.assertEqual(self.engine.group(group_id)["name"], "Updated")
        self.assertEqual(self.engine.group(group_id)["members"], ["2", "4"])
        with self.assertRaises(ValueError):
            await self.engine.edit_group(group_id, "Invalid", ["missing"])
        self.assertEqual(self.engine.group(group_id)["members"], ["2", "4"])

    async def test_delete_group_preserves_blinds_and_other_groups(self):
        removed_id = await self.engine.add_group("Remove", ["1", "2"])
        kept_id = await self.engine.add_group("Keep", ["3", "4"])
        await self.engine.delete_group(removed_id)
        self.assertEqual([group["id"] for group in self.engine.data["groups"]], [kept_id])
        self.assertEqual(len(self.engine.data["blinds"]), 4)
        self.assertEqual(self.engine.group(kept_id)["members"], ["3", "4"])

    async def test_stop_during_close_reports_partly_open(self):
        await self.engine.send(["1"], "close")
        self.assertEqual(self.engine.blind("1")["state"], "closed")
        await self.engine.send(["1"], "stop")
        self.assertEqual(self.engine.blind("1")["state"], "open")
        await self.engine.assign_remote("1", 27437, 2)
        await self.engine.received(protocol.Received(27437, 2, "close", 1))
        await self.engine.received(protocol.Received(27437, 2, "stop", 2))
        self.assertEqual(self.engine.blind("1")["state"], "open")

    async def test_fallback_only_when_preferred_unavailable(self):
        self.available.remove("living")
        await self.engine.send(["1", "2"], "close")
        self.assertEqual(self.sent[0][0:2], ("front", protocol.Received(23100, 3, "close", 91 & 255)))

    async def test_fallback_checks_all_configured_proxies(self):
        self.engine.data["proxies"].append("spare")
        self.available.remove("living")
        self.available.remove("front")
        self.available.add("spare")
        await self.engine.send(["1"], "open")
        self.assertEqual(self.sent[0][0], "spare")

    async def test_parallel_commands_use_unique_counters(self):
        await asyncio.gather(self.engine.send(["1"], "open"), self.engine.send(["2"], "close"))
        self.assertEqual([row[2] for row in self.sent], [91, 92])

    async def test_independent_address_counters_and_rollover(self):
        self.engine.data["blinds"].append({"id": "5", "name": "Other address", "address": 27437,
                                           "channel": 1, "preferred_proxy": "front", "state": "unknown"})
        self.engine.data["counters"]["27437"] = 255
        await self.engine.send(["1", "5"], "open")
        self.assertEqual(self.engine.data["counters"], {"23100": 91, "27437": 256})
        self.assertEqual([(proxy, frame.address, frame.counter8) for proxy, frame, _ in self.sent],
                         [("living", 23100, 91 & 255), ("front", 27437, 0)])

    async def test_new_identity_can_pair_then_register_without_bond(self):
        self.engine.data["counters"]["27437"] = 0
        await self.engine.pair(27437, 1, "front")
        await self.engine.test_pair(27437, 1, "front")
        blind_id = await self.engine.add_blind("First", 27437, 1, "front")
        self.assertEqual(self.engine.blind(blind_id)["address"], 27437)
        self.assertEqual(self.engine.data["counters"]["27437"], 4)
        with self.assertRaises(ValueError):
            await self.engine.add_blind("Duplicate", 27437, 1, "front")

    async def test_remote_deduplication(self):
        await self.engine.assign_remote("1", 27437, 2)
        frame = protocol.Received(27437, 2, "close", 77)
        await self.engine.received(frame)
        writes = len(self.saved)
        await self.engine.received(frame)
        self.assertEqual(len(self.saved), writes)
        self.assertEqual(self.engine.blind("1")["state"], "closed")

    async def test_failed_send_keeps_counter_without_fallback_replay(self):
        async def fail(_proxy, _timings):
            raise OSError("connection lost after submit")

        self.engine._transmit = fail
        with self.assertRaises(OSError):
            await self.engine.send(["1"], "open")
        self.assertEqual(self.engine.data["counters"]["23100"], 91)
        self.assertEqual(self.engine.blind("1")["state"], "unknown")

    async def test_pair_and_test_reserve_four_counters(self):
        await self.engine.pair(23100, 5, "living")
        await self.engine.test_pair(23100, 5, "living")
        self.assertEqual([frame.action for _, frame, _ in self.sent],
                         ["pair", "stop", "open", "stop"])
        self.assertEqual([count for _, _, count in self.sent],
                         [91, 92, 93, 94])
        self.assertEqual(self.engine.data["counters"]["23100"], 94)

    async def test_external_bond_counter_advances_shared_identity(self):
        await self.engine.received(protocol.Received(23100, 1, "close", 91 & 255))
        self.assertEqual(self.engine.data["counters"]["23100"], 91)

    async def test_secondary_remote_learning_is_separate_from_transmit_mapping(self):
        self.engine.set_receiver_connected("living", True)
        self.engine.arm_remote_learning("2")
        self.assertEqual(self.engine.remote_status("2"), "listening")
        await self.engine.received(protocol.Received(27437, 8, "close", 1))
        await self.engine.received(protocol.Received(27437, 3, "open", 2))
        self.assertEqual(self.engine.remote_status("2"), "listening")
        await self.engine.received(protocol.Received(27437, 8, "open", 3))
        blind = self.engine.blind("2")
        self.assertEqual(self.engine.remote_status("2"), "learned")
        self.assertEqual((blind["remote_address"], blind["remote_channel"]), (27437, 4))
        self.assertEqual((blind["address"], blind["channel"]), (23100, 2))
        await self.engine.received(protocol.Received(27437, 8, "close", 4))
        self.assertEqual(blind["state"], "closed")

    async def test_secondary_remote_learning_times_out(self):
        self.engine._learning_seconds = 0.01
        self.engine.arm_remote_learning("1")
        await asyncio.sleep(0.03)
        self.assertEqual(self.engine.remote_status("1"), "not_learned")
        await self.engine.received(protocol.Received(27437, 1, "open", 1))
        self.assertEqual(self.engine.remote_status("1"), "not_learned")

    async def test_learning_shows_when_receiver_is_unavailable(self):
        self.engine.arm_remote_learning("1")
        self.assertEqual(self.engine.remote_status("1"), "receiver_unavailable")
        self.engine.set_receiver_connected("living", True)
        self.assertEqual(self.engine.remote_status("1"), "listening")
        self.engine.set_receiver_connected("living", False)
        self.assertEqual(self.engine.remote_status("1"), "receiver_unavailable")
        self.engine.cancel_remote_learning()

    async def test_blind_availability_uses_configured_fallback(self):
        self.assertTrue(self.engine.can_control("1"))
        self.available.remove("living")
        self.assertTrue(self.engine.can_control("1"))
        self.available.remove("front")
        self.assertFalse(self.engine.can_control("1"))
        with self.assertRaises(RuntimeError):
            await self.engine.send(["1"], "open")
        self.assertEqual(self.sent, [])


class TransportTests(unittest.TestCase):
    def _import_transport(self, get_transmitters):
        rf_mod = types.ModuleType("homeassistant.components.radio_frequency")
        rf_mod.async_get_transmitters = get_transmitters
        rf_mod.async_send_command = lambda *_args, **_kwargs: None

        er_mod = types.ModuleType("homeassistant.helpers.entity_registry")
        helpers_mod = types.ModuleType("homeassistant.helpers")
        helpers_mod.entity_registry = er_mod

        components_mod = types.ModuleType("homeassistant.components")
        components_mod.radio_frequency = rf_mod

        core_mod = types.ModuleType("homeassistant.core")
        core_mod.HomeAssistant = object

        ha_mod = types.ModuleType("homeassistant")
        ha_mod.components = components_mod
        ha_mod.core = core_mod
        ha_mod.helpers = helpers_mod

        aio_mod = types.ModuleType("aioesphomeapi")
        aio_mod.APIClient = object
        aio_mod.RadioFrequencyCapability = object
        aio_mod.RadioFrequencyInfo = object

        class _FakeCommand:
            def __init__(self, **_kwargs):
                pass

        rf_proto_mod = types.ModuleType("rf_protocols")
        rf_proto_mod.ModulationType = types.SimpleNamespace(OOK="ook")
        rf_proto_mod.RadioFrequencyCommand = _FakeCommand

        stubs = {
            "aioesphomeapi": aio_mod,
            "homeassistant": ha_mod,
            "homeassistant.components": components_mod,
            "homeassistant.components.radio_frequency": rf_mod,
            "homeassistant.core": core_mod,
            "homeassistant.helpers": helpers_mod,
            "homeassistant.helpers.entity_registry": er_mod,
            "rf_protocols": rf_proto_mod,
        }
        sys.modules.pop("alpha_rf.transport", None)
        self.addCleanup(sys.modules.pop, "alpha_rf.transport", None)
        cm = patch.dict(sys.modules, stubs)
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        return importlib.import_module("alpha_rf.transport")

    @staticmethod
    def _hass(state_value):
        states = {"radio_frequency.proxy_tx": types.SimpleNamespace(state=state_value)} if state_value is not None else {}
        return types.SimpleNamespace(states=types.SimpleNamespace(get=states.get))

    def test_transmitter_available_accepts_unknown_and_rejects_unavailable(self):
        transport = self._import_transport(lambda _hass, _freq, _mod: ["radio_frequency.proxy_tx"])
        self.assertFalse(transport.transmitter_available(self._hass(None), "radio_frequency.proxy_tx"))
        self.assertFalse(transport.transmitter_available(self._hass("unavailable"), "radio_frequency.proxy_tx"))
        self.assertTrue(transport.transmitter_available(self._hass("unknown"), "radio_frequency.proxy_tx"))
        self.assertTrue(
            transport.transmitter_available(self._hass("2026-12-12T00:00:00+00:00"), "radio_frequency.proxy_tx")
        )

    def test_transmitter_available_requires_compatible_transmitter_and_handles_errors(self):
        transport = self._import_transport(lambda _hass, _freq, _mod: ["radio_frequency.other_tx"])
        self.assertFalse(transport.transmitter_available(self._hass("unknown"), "radio_frequency.proxy_tx"))

        def _boom(_hass, _freq, _mod):
            raise RuntimeError("boom")

        transport_err = self._import_transport(_boom)
        self.assertFalse(transport_err.transmitter_available(self._hass("unknown"), "radio_frequency.proxy_tx"))


if __name__ == "__main__":
    unittest.main()
