"""Ask SDDC Manager which upgrade check sets it offers, with several target-version forms.

Sends only POST /v1/system/check-sets/queries (a query; it runs no checks) and GETs.
Prints, per variant, the resources returned and how many check sets each has.

Usage: probe-sddc-checksets.py [domain_id]   (default: the management domain)
"""

import asyncio
import json
import sys

from vcf_lifecycle import guards
from vcf_lifecycle.client import SddcClient, SddcError
from vcf_lifecycle.config import SddcSettings


def show(label: str, result: dict) -> None:
    print(f"\n== {label}  queryId={result.get('queryId')}")
    for r in result.get("resources") or []:
        sets = r.get("checkSets") or []
        print(
            f"  {r.get('resourceType')} {r.get('resourceName')} id={r.get('resourceId')} "
            f"version={r.get('resourceVersion')} checkSets={len(sets)} "
            f"{[s.get('checkSetId') for s in sets][:5]}"
        )
        if r.get("extraContext"):
            print(f"    extraContext={json.dumps(r['extraContext'])[:300]}")


async def main(domain_id: str | None) -> None:
    c = SddcClient(SddcSettings.from_env())
    try:
        if domain_id is None:
            domains = await c.domains()
            domain_id = next(d["id"] for d in domains if d.get("type") == "MANAGEMENT")
        print("domain:", domain_id)
        release = await c.release(domain_id)
        target = guards.sddc_planned_target(release)
        print("planned VCF target:", target)
        builds = sorted(
            {
                guards.sddc_bundle_to_version(b)
                for b in await c.bundles()
                if guards.sddc_bundle_type(b) == guards.SDDC_MANAGER
            }
        )
        print("SDDC_MANAGER bundle toVersions:", builds)

        async def query(resources):
            domain = {"domainId": domain_id}
            if resources is not None:
                domain["resources"] = resources
            try:
                return await c.post(
                    "/system/check-sets/queries", {"checkSetType": "UPGRADE", "domains": [domain]}
                )
            except SddcError as e:
                return {"queryId": f"ERROR {e}"}

        show("no resources (what the domain offers)", await query(None))
        for version in [target, *builds, "General Upgrade Readiness"]:
            if version:
                rs = [{"resourceType": "SDDC_MANAGER", "resourceTargetVersion": version}]
                show(f"SDDC_MANAGER at {version!r}", await query(rs))
                rs = [{"resourceType": "DOMAIN", "resourceTargetVersion": version}]
                show(f"DOMAIN at {version!r}", await query(rs))
    finally:
        await c.aclose()


asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
