# Alpha RF Blinds for Home Assistant

Control Alpha Navigator RMS113 blinds using ESPHome 433.92 MHz OOK RF proxies. The integration provides an individual cover per blind, saved group covers, and actions for any selection of blinds. Blinds with the same RF address and chosen proxy are sent in one channel-map transmission for simple Open, Close, and Stop commands.

**Release status:** The existing four-blind installation has passed supervised individual and group Open/Close checks. First-blind pairing without Bond, importing arbitrary Bond setups, a second RF proxy, and the new percentage calibration and control still require live checks before a public release.

## Requirements

- Home Assistant 2026.5 or later with the `radio_frequency` integration.
- An ESPHome CC1101 RF proxy exposing a 433.92 MHz OOK transmitter and receiver. Add another proxy for wider coverage if needed.
- On an ESP32-C3 receiver, configure `remote_receiver.receive_symbols: 1024` so the long RMS113 frame is captured in full.
- An RMS113 motor and an already paired handheld remote to put that motor into learning mode. Bond is optional.

The RF link has no motor acknowledgment or position feedback. Open and Closed are **assumed** states based on the last command heard or sent. Stop is shown as Open, which in Home Assistant also covers a blind stopped partway through travel. Percentage positions require calibration and remain time-based estimates.

## Install

Once the repository is public, add `https://github.com/Anton2079/ha-alpha-rf-blinds` in **HACS → Custom repositories**, choose **Integration**, install **Alpha RF Blinds**, and restart Home Assistant. Until then, copy `custom_components/alpha_rf` to `/config/custom_components/alpha_rf`, check the Home Assistant configuration, and restart.

The GitHub repository must contain `hacs.json`, this README, and `custom_components/alpha_rf` at its root. Do not add the larger 42A workspace to HACS.

Go to **Settings → Devices & services → Add integration → Alpha RF Blinds**. Select an ESPHome RF transmitter, then choose one setup route.

### Pair the first blind without Bond

1. Name the blind. The integration creates a new RF controller address and reserves its rolling counter before any transmission.
2. Use the blind's already paired handheld remote to put the motor into learning mode: press **Up** and **Down** together once, then **Stop** eight times, following the motor's instructions. Confirm its learning jog.
3. The integration transmits Pair and Stop. Confirm the pairing jog.
4. The integration transmits a brief Open/Stop control test. Confirm movement. The cover is saved only after this confirmation.

If setup is interrupted, starting the direct setup again resumes the reserved address and counter. Do not repeatedly transmit Pair without checking the motor. Test this route on a spare motor before relying on it.

### Import existing blinds from Bond

For a Bond bridge already set up in Home Assistant, choose **Configure → Import from a configured Bond bridge**, select that bridge and a preferred RF proxy, then select its RMS113 blinds. Alpha RF uses Bond's saved local token for discovery without copying it into Alpha RF storage. For a bridge not configured in Home Assistant, use **Import more blinds from Bond** and enter its local host and token. Names can be anything. Each selected blind needs a unique RF address and channel combination; different RF addresses are supported. The integration stores the selected identities and latest rolling counter per address.

Keep Bond available until the imported covers pass supervised tests. If Bond transmits later, use **Resync counter from Bond** in the integration options. Normal control uses ESPHome, not Bond.

## Control blinds

Use each blind's cover to Open, Close, or Stop it. Add a saved group under **Settings → Devices & services → Alpha RF Blinds → Configure → Add blind group**. Groups appear as devices with cover entities. The same menu lets you edit or delete groups without deleting individual blinds.

For an arbitrary selection, use **Developer Tools → Actions → Alpha RF: Send Alpha RF command** (`alpha_rf.send`). Select individual or group covers and choose `open`, `close`, or `stop`. Automations can call the same action:

```yaml
action: alpha_rf.send
data:
  entity_id:
    - cover.example_blind_one
    - cover.example_blind_two
  command: open
```

Use entity IDs from your installation. Duplicate group members are sent once. A selection spanning addresses or proxies needs one transmission for each address/proxy set.

Each blind has a preferred RF proxy. If it is unavailable before transmission, another configured proxy may be selected. Commands are never automatically retried after submission because the motor cannot acknowledge them. A cover is Unavailable when no configured proxy can control it; this does not prove the motor heard a command.

### Estimated percentage position

Choose **Settings → Devices & services → Alpha RF Blinds → Configure → Calibrate percentage position** for each blind. Watch the blind through a full Close, Open, and Close cycle. Confirm each end limit as soon as the motor stops. The integration records separate opening and closing times, then enables Home Assistant's position slider for that blind. **0% means fully closed; 100% means fully open.** Calibrate a saved group's members individually before its slider appears. Recalibrate if the blind's speed or limits change.

### Sideways blinds

For a blind that travels left/right, choose **Configure → Set a blind's movement direction** and turn on **Moves sideways**. Home Assistant then displays that blind as a curtain. The percentage still measures how open the opening is: 0% closed, 100% open, whichever side the blind stacks on. The curtain device class changes the display, but Home Assistant's standard cover controls may still label actions Open and Close rather than Left and Right.

If Home Assistant's current **Open** command physically *closes* that blind, also turn on **Reverse Open and Close RF commands**. Change this only while the blind is stopped. Reversal clears that blind's old position estimate and travel-time calibration; run calibration again before using percentages. Existing blinds default to vertical display and normal RF direction, so an upgrade does not change their movement. A group containing both normal and reversed blinds needs separate RF packets for Open/Close, since the same RF action would move those motors in opposite logical directions.

Use a blind or group cover's position slider, or call **Developer Tools → Actions → Alpha RF: Set estimated Alpha RF position** (`alpha_rf.set_position`) for any selection:

```yaml
action: alpha_rf.set_position
data:
  entity_id:
    - cover.example_blind_one
    - cover.example_blind_two
  position: 35
```

The integration first runs a blind with an unknown or uncertain position to its closed limit, then moves it to the requested percentage. Requests for 0% or 100% run to the end limit without a timed Stop. Intermediate requests send a timed Stop, so a percentage group move may use several RF packets even when ordinary group Open and Close use one. Compatible starts and Stops share a channel-map packet. Each packet uses a fresh rolling counter.

The cover's `position_confidence` attribute is `estimated`, `uncertain`, or `unknown`. A learned handheld remote's Open, Close, and Stop presses update the time-based estimate. If all receivers disconnect or Home Assistant restarts while it could have missed a remote press, the saved estimate is marked uncertain. A movement interrupted by restart becomes unknown. A group reports a percentage only when every member has an estimate and the estimates differ by no more than five points. RF reception and timed travel cannot prove the blind reached the requested position; check the physical blind during initial calibration and testing.

## Add more blinds and proxies

Open the integration's **Configure** menu to add another proxy, assign a blind's preferred proxy, pair another blind, or import more Bond blinds. Pairing offers an existing RF controller address with an unused channel, or a new address. Each address has its own rolling counter and up to 16 channels.

The later pairing flow uses the same learning jog, Pair/Stop, and Open/Stop confirmations as first setup. A failed or interrupted attempt keeps counters already reserved; it does not create a cover until movement is confirmed. If a channel becomes occupied during the flow, the blind is not added.

## Track a secondary handheld remote

Open an individual blind's device page and press **Learn secondary handheld remote**. This listens for a single-channel Open press for three minutes and records the remote's RF address and channel. It does **not** pair a controller to the motor. The **Secondary remote status** sensor shows `listening`, `receiver_unavailable`, `learned`, or `not_learned`; its attributes include the learned mapping. A physical remote press can then update the cover's assumed state. Captures heard by both proxies are deduplicated.

For a CC1101 with separate TX and RX pins, an ESP32-C3 receive section may look like:

```yaml
remote_receiver:
  id: rf_rx
  pin: GPIO4  # use the pin wired to CC1101 GDO2
  receive_symbols: 1024
  dump: raw
```

## Upgrade an existing installation

This release keeps the current stored `proxies`, `blinds`, `groups`, and `counters` data format. Existing blind and group IDs, device IDs, and cover entity IDs are retained. The new setup routes affect new installs; an installed Alpha RF entry continues loading its existing data. Back up Home Assistant before upgrading and verify its covers, groups, mappings, and counters after restart.

## Development and release checks

Run `python3 -m unittest discover -s tests -v` and `python3 -m compileall -q custom_components/alpha_rf` from this directory. The GitHub workflow also runs HACS validation and Hassfest after publication. Tests use synthetic RF addresses and counters; never commit real RF captures, Home Assistant or Bond credentials, ESPHome keys, or diagnostic exports.

Before the first public release, complete supervised direct pairing on a spare motor; arbitrary Bond import; second-proxy and fallback checks; calibration and several observed percentage moves in both directions; mixed group percentage moves; a fresh HACS installation, restart, upgrade, and removal; and a regression check that the existing covers retain their entity IDs. Confirm the HACS and Hassfest checks pass.
