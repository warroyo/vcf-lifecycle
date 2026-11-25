# Management component upgrade order (VCF 9.1.x)

Documented rules for patching management components through Fleet LCM:

1. `VCF_FLEET_LCM` first. Fleet LCM prechecks refuse other components until it is at the
   target version, and it drives the patching of everything else.
2. `VCF_FLEET_DEPOT` next, then `VSP` (the VCF services runtime). Run nothing else while the
   depot patches.
3. `OPS` on its own. Never run it in parallel with any other component.
4. The remaining components (`VCFMS_METRICS_STORE`, `OPS_DATA_PLATFORM`, `VIDB`, `SALT`,
   `SALT_RAAS`, `VCFA`, `VCD_MIGRATOR`, `VCF_SDDC_LCM`, `TELEMETRY_ACCEPTOR`) have no
   documented order. Do them one at a time, in the order the Upgrade Planner export lists
   them.

Skip any component already at the plan's target version. When the release notes for the
target version give a different order, follow the release notes.

Sources: the VCF 9.1.x release notes for the target version, and Broadcom KB 440630
(https://knowledge.broadcom.com/external/article/440630), which says a mandatory sequence
applies to 9.1 upgrades.
