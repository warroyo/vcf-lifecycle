"""NSX, vCenter and ESX upgrades through SDDC Manager: one read, three approval-gated writes.

SDDC Manager's sequential order decides what may run. Domains planned for the optimized
maintenance window are refused, because that splits the vCenter upgrade in two.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from typing import Any, Literal

import httpx
from fastmcp import Context, FastMCP
from mcp.types import InputRequiredResult

from . import guards
from .client import SddcClient, SddcError
from .sddc import _confirm, _lookup, _started

BACKED_UP = "Accept only if you have a current backup of it and a maintenance window."
READ_ERRORS = (SddcError, httpx.HTTPError, ValueError)


def _temporary_network(
    mechanism: str, ip: str | None, mask: str | None, gateway: str | None
) -> tuple[dict[str, Any], str | None]:
    given = [ip, mask, gateway]
    if mechanism == "InPlace":
        # SDDC Manager rejects any temporaryNetwork for InPlace, AUTOMATIC included.
        if any(given):
            return {}, "Refused: an InPlace upgrade uses no temporary address."
        return {}, None
    if not any(given):
        return {"networkMode": "AUTOMATIC"}, None
    if not all(given):
        return {}, "Refused: give temporary_ip, subnet_mask and gateway, or none of them."
    try:
        net = ipaddress.IPv4Interface(f"{ip}/{mask}")
        gw = ipaddress.IPv4Address(str(gateway))
    except ValueError as e:
        return {}, f"Refused: the temporary network is not valid: {e}."
    if gw not in net.network or gw == net.ip:
        return {}, f"Refused: gateway {gateway} does not fit {net}."
    return {
        "networkMode": "STATIC",
        "ipAddress": str(net.ip),
        "subnetMask": str(net.netmask),
        "gateway": str(gw),
    }, None


async def _bundle_turn(
    c: SddcClient, domain_id: str, bundle_id: str, component: str, step: str,
    cluster_id: str | None = None,
) -> tuple[dict[str, Any], str, dict[str, Any], str | None]:
    """(domain, target, bundle, refusal): the checks every component shares."""
    domain, refusal = await _lookup(c, domain_id)
    if refusal or domain is None:
        return {}, "", {}, refusal
    refusal = guards.sddc_nothing_running(await c.tasks(), await c.upgrades())
    if refusal:
        return {}, "", {}, refusal
    release = await c.release(domain_id)
    target = guards.sddc_planned_target(release)
    if target is None:
        return {}, "", {}, (
            f"Refused: domain {domain.get('name')} has no planned target release. "
            "Run sddc_plan first."
        )
    refusal = guards.sddc_no_custom_bom(release)
    if refusal:
        return {}, "", {}, refusal
    if (release.get("upgradeSequence") or {}).get("optimizedMaintenanceWindow"):
        return {}, "", {}, (
            "Refused: this domain is planned for the optimized maintenance window. Only the "
            "sequential order is supported; do this step in the VCF Operations UI."
        )
    bundle, refusal = guards.sddc_upgrade_bundle(
        await c.upgradables(domain_id, target),
        await c.bundles(),
        bundle_id,
        domain_id,
        target,
        component,
        cluster_id,
    )
    if refusal or bundle is None:
        return {}, "", {}, refusal
    sequences = await c.get(
        f"/upgradables/domains/{domain_id}/upgrade-sequences", targetVersion=target
    )
    return domain, target, bundle, guards.sddc_sequence_turn(sequences, step)


async def _send(c: SddcClient, what: str, body: dict[str, Any]) -> str:
    try:
        resp = await c.post("/upgrades", body)
    except READ_ERRORS as e:
        if isinstance(e, SddcError) and e.status is not None and 400 <= e.status < 500:
            return f"SDDC Manager rejected the {what}: {e}"
        return (
            f"The {what} request failed after it was sent ({type(e).__name__}: {e}). It may have "
            "started. Check sddc_upgrades; do not send it again."
        )
    return _started(what, resp)


def _domain_body(bundle_id: str, domain_id: str) -> dict[str, Any]:
    return {
        "bundleId": bundle_id,
        "resourceType": "DOMAIN",
        "resourceUpgradeSpecs": [{"resourceId": domain_id, "upgradeNow": True}],
    }


def register_sddc_components(mcp: FastMCP, get_client: Callable[[], SddcClient]) -> None:
    @mcp.tool
    async def sddc_upgrade_options(domain_id: str, target_version: str) -> dict[str, Any]:
        """What the NSX, vCenter and ESX upgrades of a domain need: the NSX and vCenter
        instances, vCenter upgrade mechanisms, clusters with their ESX versions, and the
        cluster images in SDDC Manager. Failed reads are listed in `errors`."""
        c = get_client()
        errors: list[str] = []

        async def read(path: str, **params: Any) -> Any:
            try:
                return await c.get(path, **params)
            except READ_ERRORS as e:
                errors.append(f"{path}: {e}")
                return {}

        async def elements(path: str) -> list[dict[str, Any]]:
            return (await read(path)).get("elements") or []

        hosts = await elements("/hosts")
        mechanisms = await read(
            f"/upgradables/domains/{domain_id}/vcenter-upgrade-mechanisms",
            targetVersion=target_version,
        )
        return {
            "nsx": [
                {
                    "fqdn": n.get("vipFqdn"),
                    "version": n.get("version"),
                    "status": n.get("status"),
                    "domains": [d.get("name") for d in n.get("domains") or []],
                }
                for n in guards.sddc_in_domain(await elements("/nsxt-clusters"), domain_id)
            ],
            "vcenters": [
                {k: v.get(k) for k in ("id", "fqdn", "version", "status")}
                for v in guards.sddc_in_domain(await elements("/vcenters"), domain_id)
            ],
            "vcenter_mechanisms": mechanisms.get("targetVersionUpgradeMechanisms") or [],
            "clusters": [
                {
                    "id": k.get("id"),
                    "name": k.get("name"),
                    "status": k.get("status"),
                    "image_based": k.get("isImageBased"),
                    "hosts": len(k.get("hosts") or []),
                    "esx_versions": sorted(
                        {
                            str(h.get("esxiVersion"))
                            for h in hosts
                            if h.get("id") in {x.get("id") for x in k.get("hosts") or []}
                        }
                    ),
                }
                for k in guards.sddc_in_domain(await elements("/clusters"), domain_id)
            ],
            "images": [
                {
                    "id": p.get("personalityId"),
                    "name": p.get("personalityName"),
                    "esx_version": ((p.get("softwareInfo") or {}).get("baseImage") or {}).get(
                        "version"
                    ),
                }
                for p in await elements("/personalities")
            ],
            "errors": errors,
        }

    @mcp.tool
    async def sddc_upgrade_nsx(
        domain_id: str, bundle_id: str, stage: Literal["manager", "dataplane"], ctx: Context
    ) -> str | InputRequiredResult:
        """Upgrade NSX of a domain after approval, in two runs of the same bundle: stage
        manager (NSX Managers), then stage dataplane (Edge clusters and finalize) after vCenter
        and ESX. Returns the SDDC task id."""
        c = get_client()
        manager = stage == "manager"
        try:
            domain, _, bundle, refusal = await _bundle_turn(
                c, domain_id, bundle_id, guards.NSX_BUNDLE,
                "NSX_T_MANAGER" if manager else "NSX_T_DATAPLANE",
            )
            if refusal:
                return refusal
            nsx = guards.sddc_in_domain(await c.elements("/nsxt-clusters"), domain_id)
            if len(nsx) != 1 or not nsx[0].get("vipFqdn"):
                return f"Refused: expected one NSX instance in the domain, found {len(nsx)}."
            shared = ", ".join(str(d.get("name")) for d in nsx[0].get("domains") or [])
            impact = (
                "Upgrades the NSX Managers only."
                if manager
                else "Upgrades ALL NSX Edge clusters and finalizes NSX. Edge traffic can be "
                "interrupted."
            )
            stop = await _confirm(
                ctx,
                "NSX upgrade",
                f"Approve NSX {stage} upgrade in domain {domain.get('name')} (id {domain_id})?\n"
                f"NSX: {nsx[0]['vipFqdn']} (used by domains: {shared})\n"
                f"Current version: {nsx[0].get('version')}\n"
                f"Target version: {guards.sddc_bundle_to_version(bundle)}\nBundle: {bundle_id}\n"
                f"{impact}\n{BACKED_UP}",
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"NSX upgrade not started, a check failed: {e}"
        # Exactly one of the two flags may be true, and nsxtId is the VIP FQDN, not the id.
        body = {
            **_domain_body(bundle_id, domain_id),
            "nsxtUpgradeUserInputSpecs": [
                {
                    "nsxtId": nsx[0]["vipFqdn"],
                    "nsxtUpgradeOptions": {
                        "isMpUpgrade": manager,
                        "isDatapathApplianceUpgrade": not manager,
                    },
                }
            ],
        }
        return await _send(c, f"NSX {stage} upgrade in domain {domain.get('name')}", body)

    @mcp.tool
    async def sddc_upgrade_vcenter(
        domain_id: str,
        bundle_id: str,
        mechanism: Literal["ReducedDowntimeMigration", "InPlace"],
        ctx: Context,
        temporary_ip: str | None = None,
        subnet_mask: str | None = None,
        gateway: str | None = None,
    ) -> str | InputRequiredResult:
        """Upgrade vCenter of a domain after approval. The user chooses the mechanism from
        sddc_upgrade_options. ReducedDowntimeMigration switches over by itself when it is
        prepared; its temporary address is automatic unless all three values are given.
        Returns the SDDC task id."""
        c = get_client()
        try:
            network, refusal = _temporary_network(mechanism, temporary_ip, subnet_mask, gateway)
            if refusal:
                return refusal
            domain, target, bundle, refusal = await _bundle_turn(
                c, domain_id, bundle_id, guards.VCENTER_BUNDLE, "VCENTER"
            )
            if refusal:
                return refusal
            data = await c.get(
                f"/upgradables/domains/{domain_id}/vcenter-upgrade-mechanisms",
                targetVersion=target,
            )
            offered = [
                m
                for m in data.get("targetVersionUpgradeMechanisms") or []
                if m.get("targetVersion") == target
            ]
            names = [n for m in offered for n in m.get("upgradeMechanisms") or []]
            if mechanism not in names:
                return (
                    f"Refused: SDDC Manager does not offer {mechanism} for {target}. "
                    f"Offered: {', '.join(names) or 'none'}."
                )
            vcenters = guards.sddc_in_domain(await c.elements("/vcenters"), domain_id)
            if len(vcenters) != 1:
                return f"Refused: expected one vCenter in the domain, found {len(vcenters)}."
            vc = vcenters[0]
            impact = (
                "Deploys a new appliance and switches over AUTOMATICALLY when it is prepared; "
                f"vCenter is down during the switchover.\nTemporary network: {network}"
                if mechanism == "ReducedDowntimeMigration"
                else "vCenter is down for the whole upgrade."
            )
            if any((m.get("metadata") or {}).get("isWorkloadManagementImpacted") for m in offered):
                impact += "\nSDDC Manager reports that workload management (Supervisor) is impacted."
            stop = await _confirm(
                ctx,
                "vCenter upgrade",
                f"Approve vCenter upgrade in domain {domain.get('name')} (id {domain_id})?\n"
                f"vCenter: {vc.get('fqdn')}\nCurrent version: {vc.get('version')}\n"
                f"Target version: {guards.sddc_bundle_to_version(bundle)}\nBundle: {bundle_id}\n"
                f"Mechanism: {mechanism}\n{impact}\n{BACKED_UP}",
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"vCenter upgrade not started, a check failed: {e}"
        spec: dict[str, Any] = {
            "resourceId": vc.get("id"),
            "upgradeMechanism": mechanism,
        }
        if network:
            spec["temporaryNetwork"] = network
        if mechanism == "ReducedDowntimeMigration":
            spec["switchoverType"] = "AUTOMATIC"
        body = {**_domain_body(bundle_id, domain_id), "vcenterUpgradeUserInputSpecs": [spec]}
        return await _send(c, f"vCenter upgrade in domain {domain.get('name')}", body)

    @mcp.tool
    async def sddc_upgrade_esx(
        domain_id: str,
        bundle_id: str,
        cluster_id: str,
        image_id: str,
        ctx: Context,
        quick_boot: bool = False,
    ) -> str | InputRequiredResult:
        """Upgrade the ESX hosts of ONE cluster to a cluster image after approval. The image
        must already be in SDDC Manager (sddc_upgrade_options) and hold the bundle's ESX
        version. Returns the SDDC task id."""
        c = get_client()
        try:
            domain, _, bundle, refusal = await _bundle_turn(
                c, domain_id, bundle_id, guards.ESX_BUNDLE, "ESX_HOST", cluster_id
            )
            if refusal:
                return refusal
            cluster, refusal = guards.sddc_cluster(
                await c.elements("/clusters"), cluster_id, domain_id
            )
            if refusal or cluster is None:
                return refusal or "Refused: unknown cluster."
            if cluster.get("status") != "ACTIVE" or cluster.get("isImageBased") is not True:
                return (
                    f"Refused: cluster {cluster.get('name')} is {cluster.get('status')}, image "
                    f"based: {cluster.get('isImageBased')}. It must be ACTIVE and image based."
                )
            version = guards.sddc_bundle_to_version(bundle)
            image, refusal = guards.sddc_image(
                await c.elements("/personalities"), image_id, version
            )
            if refusal or image is None:
                return refusal or "Refused: unknown image."
            ids = {h.get("id") for h in cluster.get("hosts") or []}
            hosts = [h for h in await c.elements("/hosts") if h.get("id") in ids]
            if not ids or len(hosts) != len(ids):
                return f"Refused: read {len(hosts)} of {len(ids)} hosts of the cluster."
            if all(h.get("esxiVersion") == version for h in hosts):
                return f"Refused: every host of cluster {cluster.get('name')} is at {version}."
            listed = "\n".join(
                f"- {h.get('fqdn')} at {h.get('esxiVersion')} ({h.get('status')})" for h in hosts
            )
            stop = await _confirm(
                ctx,
                "ESX upgrade",
                f"Approve ESX upgrade of cluster {cluster.get('name')} (id {cluster_id}) in domain "
                f"{domain.get('name')}?\nTarget version: {version}\nBundle: {bundle_id}\n"
                f"Cluster image: {image.get('personalityName')} ({image_id})\n"
                f"Quick Boot: {quick_boot}\nHosts ({len(hosts)}):\n{listed}\n"
                "Hosts go into maintenance mode and restart; VMs are migrated off them. The image "
                "replaces the software on the hosts, vendor add-ons and drivers included.\n"
                "Accept only if you checked the image's contents and have a maintenance window.",
            )
            if stop is not None:
                return stop
        except READ_ERRORS as e:
            return f"ESX upgrade not started, a check failed: {e}"
        spec: dict[str, Any] = {
            "resourceId": cluster_id,
            "upgradeNow": True,
            "personalitySpec": {"personalityId": image_id},
        }
        if quick_boot:
            spec["esxUpgradeOptionsSpec"] = {"enableQuickboot": True}
        body = {
            "bundleId": bundle_id,
            "resourceType": "CLUSTER",
            "resourceUpgradeSpecs": [spec],
        }
        return await _send(c, f"ESX upgrade of cluster {cluster.get('name')}", body)
