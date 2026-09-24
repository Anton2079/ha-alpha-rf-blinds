# First public release checklist

This repository is prepared for a HACS **custom repository**, not the default HACS catalog. Do not publish a release until the checks below pass.

1. Use `Anton2079/ha-alpha-rf-blinds` for the GitHub repository. The manifest already links its README and Issues page and lists `@Anton2079` as maintainer. Set a short GitHub description and topics, and enable Issues.
2. Test first-blind pairing without Bond on a spare RMS113 motor. Verify the learning jog, Pair/Stop jog, Open/Stop control test, and counter survival across an interrupted flow and restart.
3. Test Bond discovery and selection using arbitrary blind names and at least two RF addresses. Confirm duplicate address/channel selection is rejected and counters never move backward.
4. Test the second ESPHome RF proxy, preferred proxy selection, fallback before transmission, commands spanning proxies, remote reception, and group channel maps.
5. Back up the existing Home Assistant installation. Upgrade it and confirm individual and group device/entity IDs, remote mappings, stored counters, and Open/Close/Stop behavior are retained.
6. Install from HACS on a fresh Home Assistant instance. Check setup through both routes, restart, upgrade, and removal.
7. Run the local tests and confirm the GitHub HACS and Hassfest checks pass. Audit the exact committed files for passwords, tokens, RF captures, diagnostic exports, local hostnames, and live RF addresses/counters.
8. Publish the GitHub repository and a versioned release after all checks pass. Give users its URL and the installation instructions in README.

The `0.2.0` manifest version is reserved for this release work; it does not mean the hardware or HACS checks have passed.
