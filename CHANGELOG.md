# Changelog

## Unreleased

- Treat online `radio_frequency` transmitters in the initial `unknown` state as available instead of falling back to another proxy.
- Run ESPHome proxy receive loops as config-entry background tasks for Home Assistant 2026.12 compatibility.
- Remove the duplicate core `rf-protocols` requirement from `manifest.json` (provided via `radio_frequency`) for Hassfest compatibility.
- Add per-blind sideways curtain display and optional Open/Close RF reversal, with calibration reset when reversal changes.
- Import blinds from an existing Home Assistant Bond bridge without re-entering its local token.
- Add guided opening and closing travel-time calibration per blind.
- Add estimated cover percentage control for individual blinds, saved groups, and arbitrary selections.
- Batch compatible movement starts and stops while reserving a unique counter for every RF packet.
- Track learned remote movement with the same clock, retain settled estimates across restarts, and mark missed-reception estimates uncertain.
- Add first-blind pairing without Bond, with persistent rolling-counter reservation.
- Discover and select arbitrary RMS113 Bond devices across multiple RF addresses.
- Add later Bond import and address choice when pairing another blind.
- Preserve the stored format and entity identities of existing installations.
- Add release validation and synthetic RF protocol fixtures.

The first public version will be tagged after hardware and fresh-install checks.
