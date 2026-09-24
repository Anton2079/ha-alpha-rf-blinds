"""Setup, Bond import, grouping, proxy assignment, and guided pairing."""

from __future__ import annotations

import time
import copy
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.selector import SelectOptionDict, SelectSelector, SelectSelectorConfig
from homeassistant.helpers.storage import Store

from .bond_import import discover_bond
from .const import DOMAIN, STORE_VERSION
from .engine import AlphaEngine
from .identity import imported_data, new_address, next_channel, validate_candidates
from .transport import compatible_transmitters, transmit, transmitter_available


class AlphaConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        return AlphaOptionsFlow(entry)

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        await self.async_set_unique_id("alpha_rf_home")
        self._abort_if_unique_id_configured()
        try:
            choices = compatible_transmitters(self.hass)
        except Exception:
            choices = []
        if not choices:
            return self.async_abort(reason="no_transmitters")
        if user_input is not None:
            self._proxy = user_input["proxy"]
            return await self.async_step_setup_method()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required("proxy"): vol.In(choices)}),
        )

    async def async_step_setup_method(self, _user_input=None):
        return self.async_show_menu(step_id="setup_method", menu_options=["pair_first", "bond"])

    async def async_step_pair_first(self, user_input: dict[str, Any] | None = None):
        if user_input is None:
            return self.async_show_form(step_id="pair_first", data_schema=vol.Schema({vol.Required("name"): str}))
        name = user_input["name"].strip()
        if not name:
            return self.async_show_form(step_id="pair_first", data_schema=vol.Schema({vol.Required("name"): str}), errors={"name": "required"})
        self._draft_store = Store(self.hass, STORE_VERSION, "alpha_rf_pairing_draft")
        data = await self._draft_store.async_load()
        if data is None:
            address = new_address(set())
            data = {"proxies": [self._proxy], "blinds": [], "groups": [], "counters": {str(address): 0}}
        else:
            if data.get("blinds"):
                return self.async_create_entry(title="Alpha RF", data={"bootstrap": data, "setup_method": "pair"})
            address = int(next(iter(data["counters"])))
            data["proxies"] = [self._proxy]
        await self._draft_store.async_save(data)

        async def save(updated):
            await self._draft_store.async_save(copy.deepcopy(updated))

        async def send(proxy, timings):
            await transmit(self.hass, proxy, timings)

        self._draft_engine = AlphaEngine(data, save, send, lambda proxy: transmitter_available(self.hass, proxy))
        self._draft = {"name": name, "address": address, "channel": 1, "proxy": self._proxy}
        return await self.async_step_initial_learning()

    async def async_step_initial_learning(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input["jogged"]:
                errors["base"] = "wait_for_jog"
            else:
                try:
                    await self._draft_engine.pair(self._draft["address"], 1, self._proxy)
                except Exception:
                    errors["base"] = "transmit_failed"
                else:
                    return await self.async_step_initial_pair_result()
        return self.async_show_form(step_id="initial_learning", data_schema=vol.Schema({vol.Required("jogged", default=False): bool}), errors=errors)

    async def async_step_initial_pair_result(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input["jogged"]:
                return self.async_abort(reason="pair_not_confirmed")
            try:
                await self._draft_engine.test_pair(self._draft["address"], 1, self._proxy)
            except Exception:
                errors["base"] = "transmit_failed"
            else:
                return await self.async_step_initial_test_result()
        return self.async_show_form(step_id="initial_pair_result", data_schema=vol.Schema({vol.Required("jogged", default=False): bool}), errors=errors)

    async def async_step_initial_test_result(self, user_input=None):
        if user_input is not None:
            if not user_input["moved"]:
                return self.async_abort(reason="test_not_confirmed")
            await self._draft_engine.add_blind(self._draft["name"], self._draft["address"], 1, self._proxy)
            bootstrap = copy.deepcopy(self._draft_engine.data)
            return self.async_create_entry(title="Alpha RF", data={"bootstrap": bootstrap, "setup_method": "pair"})
        return self.async_show_form(step_id="initial_test_result", data_schema=vol.Schema({vol.Required("moved", default=False): bool}))

    async def async_step_bond(self, user_input: dict[str, Any] | None = None):
        errors = {}
        if user_input is not None:
            try:
                self._candidates = await discover_bond(self.hass, user_input["host"], user_input["token"])
                if not self._candidates:
                    raise ValueError("No RMS113 blinds found")
            except Exception:
                errors["base"] = "import_failed"
            else:
                return await self.async_step_bond_select()
        return self.async_show_form(
            step_id="bond",
            data_schema=vol.Schema({
                vol.Required("host"): str,
                vol.Required("token"): str,
            }),
            errors=errors,
        )

    async def async_step_bond_select(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                selected = validate_candidates(self._candidates, user_input["devices"], [])
                bootstrap = imported_data(selected, self._proxy)
            except (KeyError, ValueError):
                errors["base"] = "invalid_selection"
            else:
                return self.async_create_entry(title="Alpha RF", data={"bootstrap": bootstrap})
        choices = [SelectOptionDict(value=b["bond_id"], label=f'{b["name"]} · {b["address"]}/{b["channel"]}') for b in self._candidates]
        return self.async_show_form(step_id="bond_select", data_schema=vol.Schema({
            vol.Required("devices"): SelectSelector(SelectSelectorConfig(options=choices, multiple=True)),
        }), errors=errors)


class AlphaOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, entry: config_entries.ConfigEntry) -> None:
        self._entry = entry
        self._pending: dict[str, Any] = {}

    @property
    def engine(self):
        return self.hass.data[DOMAIN]["entries"][self._entry.entry_id]["engine"]

    def _finish(self):
        return self.async_create_entry(title="", data={"revision": time.time()})

    async def async_step_init(self, _user_input=None):
        return self.async_show_menu(
            step_id="init",
            menu_options=["add_proxy", "set_proxy", "set_direction", "add_group", "edit_group", "delete_group", "add_blind", "calibrate", "import_bond_saved", "import_bond", "sync_counter"],
        )

    async def async_step_calibrate(self, user_input=None):
        if user_input is not None:
            self._pending["calibrate_blind"] = user_input["blind"]
            return await self.async_step_calibrate_home()
        return self.async_show_form(step_id="calibrate", data_schema=vol.Schema({
            vol.Required("blind"): vol.In({b["id"]: b["name"] for b in self.engine.data["blinds"]}),
        }))

    async def async_step_calibrate_home(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input["start"]:
                errors["base"] = "not_ready"
            else:
                try:
                    await self.engine.send([self._pending["calibrate_blind"]], "close")
                except Exception:
                    errors["base"] = "transmit_failed"
                else:
                    return await self.async_step_calibrate_at_closed()
        return self.async_show_form(step_id="calibrate_home", data_schema=vol.Schema({
            vol.Required("start", default=False): bool,
        }), errors=errors)

    async def async_step_calibrate_at_closed(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input["confirmed"]:
                errors["base"] = "wait_for_limit"
            else:
                blind_id = self._pending["calibrate_blind"]
                await self.engine.confirm_endpoint(blind_id, 0)
                try:
                    await self.engine.send([blind_id], "open")
                    self._calibration_started = time.monotonic()
                except Exception:
                    errors["base"] = "transmit_failed"
                else:
                    return await self.async_step_calibrate_at_open()
        return self.async_show_form(step_id="calibrate_at_closed", data_schema=vol.Schema({
            vol.Required("confirmed", default=False): bool,
        }), errors=errors)

    async def async_step_calibrate_at_open(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input["confirmed"]:
                errors["base"] = "wait_for_limit"
            else:
                blind_id = self._pending["calibrate_blind"]
                seconds = time.monotonic() - self._calibration_started
                try:
                    await self.engine.set_calibration(blind_id, "open", seconds)
                    await self.engine.confirm_endpoint(blind_id, 100)
                    await self.engine.send([blind_id], "close")
                    self._calibration_started = time.monotonic()
                except ValueError:
                    errors["base"] = "invalid_travel_time"
                except Exception:
                    errors["base"] = "transmit_failed"
                else:
                    return await self.async_step_calibrate_complete()
        return self.async_show_form(step_id="calibrate_at_open", data_schema=vol.Schema({
            vol.Required("confirmed", default=False): bool,
        }), errors=errors)

    async def async_step_calibrate_complete(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input["confirmed"]:
                errors["base"] = "wait_for_limit"
            else:
                blind_id = self._pending["calibrate_blind"]
                seconds = time.monotonic() - self._calibration_started
                try:
                    await self.engine.set_calibration(blind_id, "close", seconds)
                    await self.engine.confirm_endpoint(blind_id, 0)
                except ValueError:
                    errors["base"] = "invalid_travel_time"
                else:
                    return self._finish()
        return self.async_show_form(step_id="calibrate_complete", data_schema=vol.Schema({
            vol.Required("confirmed", default=False): bool,
        }), errors=errors)

    async def async_step_import_bond(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                self._bond_candidates = await discover_bond(self.hass, user_input["host"], user_input["token"])
                if not self._bond_candidates:
                    raise ValueError("No RMS113 blinds found")
                self._bond_proxy = user_input["proxy"]
            except Exception:
                errors["base"] = "import_failed"
            else:
                return await self.async_step_import_bond_select()
        return self.async_show_form(step_id="import_bond", data_schema=vol.Schema({
            vol.Required("host"): str,
            vol.Required("token"): str,
            vol.Required("proxy"): vol.In(self.engine.data["proxies"]),
        }), errors=errors)

    async def async_step_import_bond_saved(self, user_input=None):
        """Discover from a Bond bridge already configured in Home Assistant."""
        bridges = {entry.entry_id: entry for entry in self.hass.config_entries.async_entries("bond")
                   if entry.data.get("host") and entry.data.get("access_token")}
        if not bridges:
            return self.async_abort(reason="no_saved_bond")
        errors = {}
        if user_input is not None:
            try:
                bridge = bridges[user_input["bridge"]]
                self._bond_candidates = await discover_bond(
                    self.hass, bridge.data["host"], bridge.data["access_token"])
                if not self._bond_candidates:
                    raise ValueError("No RMS113 blinds found")
                self._bond_proxy = user_input["proxy"]
            except Exception:
                errors["base"] = "import_failed"
            else:
                return await self.async_step_import_bond_select()
        return self.async_show_form(step_id="import_bond_saved", data_schema=vol.Schema({
            vol.Required("bridge"): vol.In({key: entry.title for key, entry in bridges.items()}),
            vol.Required("proxy"): vol.In(self.engine.data["proxies"]),
        }), errors=errors)

    async def async_step_import_bond_select(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                async with self.engine._lock:
                    selected = validate_candidates(self._bond_candidates, user_input["devices"], self.engine.data["blinds"])
                    updated = imported_data(selected, self._bond_proxy, copy.deepcopy(self.engine.data))
                    await self.engine._save(updated)
                    self.engine.data = updated
                    self.engine._notify()
            except (KeyError, ValueError):
                errors["base"] = "invalid_selection"
            else:
                return self._finish()
        choices = [SelectOptionDict(value=b["bond_id"], label=f'{b["name"]} · {b["address"]}/{b["channel"]}') for b in self._bond_candidates]
        return self.async_show_form(step_id="import_bond_select", data_schema=vol.Schema({
            vol.Required("devices"): SelectSelector(SelectSelectorConfig(options=choices, multiple=True)),
        }), errors=errors)

    async def async_step_sync_counter(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                candidates = await discover_bond(self.hass, user_input["host"], user_input["token"])
                known = {b["address"] for b in self.engine.data["blinds"]}
                matching = [b for b in candidates if b["address"] in known]
                if not matching:
                    raise ValueError("No matching Bond blinds")
                async with self.engine._lock:
                    for candidate in matching:
                        key = str(candidate["address"])
                        self.engine.data["counters"][key] = max(
                            int(self.engine.data["counters"].get(key, 0)), int(candidate["counter"])
                        )
                    await self.engine._save(self.engine.data)
            except Exception:
                errors["base"] = "sync_failed"
            else:
                return self._finish()
        return self.async_show_form(step_id="sync_counter", data_schema=vol.Schema({
            vol.Required("host"): str,
            vol.Required("token"): str,
        }), errors=errors)

    async def async_step_add_proxy(self, user_input=None):
        choices = [p for p in compatible_transmitters(self.hass) if p not in self.engine.data["proxies"]]
        if not choices:
            return self.async_abort(reason="no_more_proxies")
        if user_input is not None:
            self.engine.data["proxies"].append(user_input["proxy"])
            await self.engine._save(self.engine.data)
            return self._finish()
        return self.async_show_form(step_id="add_proxy", data_schema=vol.Schema({vol.Required("proxy"): vol.In(choices)}))

    async def async_step_set_proxy(self, user_input=None):
        if user_input is not None:
            self.engine.blind(user_input["blind"])["preferred_proxy"] = user_input["proxy"]
            await self.engine._save(self.engine.data)
            self.engine._notify()
            return self._finish()
        return self.async_show_form(step_id="set_proxy", data_schema=vol.Schema({
            vol.Required("blind"): vol.In({b["id"]: b["name"] for b in self.engine.data["blinds"]}),
            vol.Required("proxy"): vol.In(self.engine.data["proxies"]),
        }))

    async def async_step_set_direction(self, user_input=None):
        if user_input is not None:
            self._pending["direction_blind"] = user_input["blind"]
            return await self.async_step_set_direction_details()
        return self.async_show_form(step_id="set_direction", data_schema=vol.Schema({
            vol.Required("blind"): vol.In({b["id"]: b["name"] for b in self.engine.data["blinds"]}),
        }))

    async def async_step_set_direction_details(self, user_input=None):
        blind = self.engine.blind(self._pending["direction_blind"])
        errors = {}
        if user_input is not None:
            try:
                await self.engine.set_blind_direction(
                    blind["id"], sideways=user_input["sideways"], reverse=user_input["reverse_direction"])
            except ValueError:
                errors["base"] = "blind_moving"
            else:
                return self._finish()
        return self.async_show_form(step_id="set_direction_details", data_schema=vol.Schema({
            vol.Required("sideways", default=blind.get("sideways", False)): bool,
            vol.Required("reverse_direction", default=blind.get("reverse_direction", False)): bool,
        }), errors=errors)

    async def async_step_add_group(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                await self.engine.add_group(user_input["name"], user_input["members"])
            except ValueError:
                errors["base"] = "invalid_group"
            else:
                return self._finish()
        options = [SelectOptionDict(value=b["id"], label=b["name"]) for b in self.engine.data["blinds"]]
        return self.async_show_form(step_id="add_group", data_schema=vol.Schema({
            vol.Required("name"): str,
            vol.Required("members"): SelectSelector(SelectSelectorConfig(options=options, multiple=True)),
        }), errors=errors)

    async def async_step_edit_group(self, user_input=None):
        groups = self.engine.data["groups"]
        if not groups:
            return self.async_abort(reason="no_groups")
        if user_input is not None:
            self._pending["group_id"] = user_input["group"]
            return await self.async_step_edit_group_details()
        return self.async_show_form(step_id="edit_group", data_schema=vol.Schema({
            vol.Required("group"): vol.In({g["id"]: g["name"] for g in groups}),
        }))

    async def async_step_edit_group_details(self, user_input=None):
        group = self.engine.group(self._pending["group_id"])
        errors = {}
        if user_input is not None:
            try:
                await self.engine.edit_group(group["id"], user_input["name"], user_input["members"])
            except ValueError:
                errors["base"] = "invalid_group"
            else:
                return self._finish()
        options = [SelectOptionDict(value=b["id"], label=b["name"]) for b in self.engine.data["blinds"]]
        return self.async_show_form(step_id="edit_group_details", data_schema=vol.Schema({
            vol.Required("name", default=group["name"]): str,
            vol.Required("members", default=group["members"]): SelectSelector(
                SelectSelectorConfig(options=options, multiple=True)),
        }), errors=errors)

    async def async_step_delete_group(self, user_input=None):
        groups = self.engine.data["groups"]
        if not groups:
            return self.async_abort(reason="no_groups")
        if user_input is not None:
            self._pending["group_id"] = user_input["group"]
            return await self.async_step_delete_group_confirm()
        return self.async_show_form(step_id="delete_group", data_schema=vol.Schema({
            vol.Required("group"): vol.In({g["id"]: g["name"] for g in groups}),
        }))

    async def async_step_delete_group_confirm(self, user_input=None):
        group = self.engine.group(self._pending["group_id"])
        errors = {}
        if user_input is not None:
            if not user_input["confirm"]:
                errors["base"] = "confirm_delete"
            else:
                group_id = group["id"]
                await self.engine.delete_group(group_id)
                registry = er.async_get(self.hass)
                unique_id = f"{self._entry.entry_id}_group_{group_id}"
                entity_id = registry.async_get_entity_id("cover", DOMAIN, unique_id)
                device_id = None
                if entity_id is not None:
                    device_id = registry.async_get(entity_id).device_id
                    registry.async_remove(entity_id)
                if device_id is not None:
                    devices = dr.async_get(self.hass)
                    device = devices.async_get(device_id)
                    if device is not None and (DOMAIN, f"group_{group_id}") in device.identifiers:
                        devices.async_remove_device(device_id)
                return self._finish()
        return self.async_show_form(step_id="delete_group_confirm", data_schema=vol.Schema({
            vol.Required("confirm", default=False): bool,
        }), errors=errors, description_placeholders={"group_name": group["name"]})

    async def async_step_add_blind(self, user_input=None):
        if user_input is not None:
            choice = user_input["address"]
            try:
                address = new_address({int(k) for k in self.engine.data["counters"]}) if choice == "new" else int(choice)
            except ValueError:
                return self.async_abort(reason="addresses_full")
            channel = next_channel(self.engine.data["blinds"], address)
            if not channel:
                return self.async_abort(reason="channels_full")
            self._pending = {"name": user_input["name"].strip(), "address": address,
                             "channel": channel, "proxy": user_input["proxy"]}
            if not self._pending["name"]:
                return self.async_show_form(step_id="add_blind", errors={"name": "required"},
                                            data_schema=self._blind_schema())
            if choice == "new":
                async with self.engine._lock:
                    self.engine.data["counters"][str(address)] = 0
                    await self.engine._save(self.engine.data)
            return await self.async_step_learning()
        return self.async_show_form(step_id="add_blind", data_schema=self._blind_schema())

    def _blind_schema(self):
        addresses = {"new": "New RF address (new controller)"}
        addresses.update({str(address): f"Existing RF address {address}" for address in sorted({int(k) for k in self.engine.data["counters"]})})
        return vol.Schema({vol.Required("name"): str,
                           vol.Required("proxy"): vol.In(self.engine.data["proxies"]),
                           vol.Required("address"): vol.In(addresses)})

    async def async_step_learning(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input["jogged"]:
                errors["base"] = "wait_for_jog"
            else:
                try:
                    await self.engine.pair(self._pending["address"], self._pending["channel"], self._pending["proxy"])
                except Exception:
                    errors["base"] = "transmit_failed"
                else:
                    return await self.async_step_pair_result()
        return self.async_show_form(step_id="learning", data_schema=vol.Schema({vol.Required("jogged", default=False): bool}), errors=errors)

    async def async_step_pair_result(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input["jogged"]:
                return self.async_abort(reason="pair_not_confirmed")
            try:
                await self.engine.test_pair(self._pending["address"], self._pending["channel"], self._pending["proxy"])
            except Exception:
                errors["base"] = "transmit_failed"
            else:
                return await self.async_step_test_result()
        return self.async_show_form(step_id="pair_result", data_schema=vol.Schema({vol.Required("jogged", default=False): bool}), errors=errors)

    async def async_step_test_result(self, user_input=None):
        if user_input is not None:
            if not user_input["moved"]:
                return self.async_abort(reason="test_not_confirmed")
            try:
                await self.engine.add_blind(self._pending["name"], self._pending["address"],
                                            self._pending["channel"], self._pending["proxy"])
            except ValueError:
                return self.async_abort(reason="channel_taken")
            return self._finish()
        return self.async_show_form(step_id="test_result", data_schema=vol.Schema({vol.Required("moved", default=False): bool}))
