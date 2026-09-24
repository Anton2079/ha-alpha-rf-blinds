# Alpha RF Blinds for Home Assistant

Control Alpha Navigator RMS113 blinds using ESPHome 433.92 MHz OOK RF proxies. The integration provides an individual cover per blind, saved group covers, and the `alpha_rf.send` action for any selection of blinds. Blinds with the same RF address and chosen proxy are sent in one channel-map transmission.

**Release status:** The existing four-blind installation has passed supervised individual and group Open/Close checks. First-blind pairing without Bond, importing arbitrary Bond setups, and a second RF proxy still require live checks on a spare motor and a fresh Home Assistant instance before a public release.

## Requirements

- Home Assistant 2026.5 or later with the `radio_frequency` integration.
- An ESPHome CC1101 RF proxy exposing a 433.92 MHz OOK transmitter and receiver. Add another proxy for wider coverage if needed.
- On an ESP32-C3 receiver, configure `remote_receiver.receive_symbols: 1024` so the long RMS113 frame is captured in full.
- An RMS113 motor and an already paired handheld remote to put that motor into learning mode. Bond is optional.

The RF link has no motor acknowledgment or position feedback. Open and Closed are **assumed** states based on the last command heard or sent. Stop is shown as Open, which in Home Assistant also covers a blind stopped partway through travel. An exact position is unavailable.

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

Enter the Bond Bridge's local host and API token, then select the RMS113 blinds to import. Names can be anything. Each selected blind needs a unique RF address and channel combination; different RF addresses are supported. The integration stores the selected identities and latest rolling counter per address. The Bond token is used for discovery and is not stored.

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

Before the first public release, complete supervised direct pairing on a spare motor; arbitrary Bond import; second-proxy and fallback checks; a fresh HACS installation, restart, upgrade, and removal; and a regression check that the existing covers retain their entity IDs. Confirm the HACS and Hassfest checks pass.
