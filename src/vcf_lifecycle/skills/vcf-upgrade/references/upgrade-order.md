# Management component upgrade order (VCF 9.1)

Source: Broadcom KB 440630, https://knowledge.broadcom.com/external/article/440630

1. `VCF_FLEET_LCM` first.
2. `VCF_FLEET_DEPOT`. Run nothing else while the depot patches.
3. `VSP`.
4. `OPS`, alone. Never in parallel with any other component.
5. Then, one at a time: `VCFMS_METRICS_STORE`, `OPS_DATA_PLATFORM`, `VIDB`, `SALT`,
   `SALT_RAAS`, `VCFA`.
6. Then `VCD_MIGRATOR`, `VCF_SDDC_LCM`, `TELEMETRY_ACCEPTOR`.

Skip any component already at the plan's target version.
