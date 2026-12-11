"""Two-way device configuration push engine (Plan -> Review Diff -> Apply -> Verify)."""

from __future__ import annotations

import asyncio
from collections import Counter, deque
from datetime import UTC, datetime, timedelta
import ipaddress
import json
import os
import re
import ssl
from typing import Any, Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field

from homenet_tools import opnsense as opnsense_mod
from homenet_tools.models import Record

from . import oui, review, store

PLAN_TTL_SECONDS = 600
HOSTNAME_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
DOMAIN_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$")

_target_locks: dict[str, asyncio.Lock] = {}


class PushError(ValueError):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


class PushWarning(BaseModel):
    severity: Literal["info", "warn", "danger"] = "warn"
    code: str
    message: str


class DiffLine(BaseModel):
    field: str
    before: Any = None
    after: Any = None


class OpnsenseHostPlanRequest(BaseModel):
    action: Literal["create", "update", "delete"] = "create"
    uuid: str | None = Field(default=None, max_length=128)
    host: str = Field(default="", max_length=63)
    domain: str = Field(default="", max_length=253)
    ip: str = Field(default="", max_length=64)
    hwaddr: str = Field(default="", max_length=128)
    descr: str = Field(default="", max_length=250)


class SwitchPortVlanPlanRequest(BaseModel):
    device: str = Field(min_length=1, max_length=64)
    port: int = Field(ge=1, le=64)
    pvid: int | None = Field(default=None, ge=1, le=4094)
    untagged: list[int] = Field(default_factory=list, max_length=16)
    tagged: list[int] = Field(default_factory=list, max_length=128)
    save: bool = True


class ApplyPlanRequest(BaseModel):
    fingerprint: str = Field(min_length=8, max_length=128)
    acknowledge_warnings: bool = False
    allow_dangerous: bool = False


def _lock_for(key: str) -> asyncio.Lock:
    lock = _target_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _target_locks[key] = lock
    return lock


def opnsense_write_configured() -> bool:
    return bool(
        os.environ.get("HOMENET_OPNSENSE_URL")
        and os.environ.get("HOMENET_OPNSENSE_WRITE_KEY")
        and os.environ.get("HOMENET_OPNSENSE_WRITE_SECRET")
    )


def pusher_configured() -> bool:
    return bool(os.environ.get("HOMENET_PUSHER_URL") and os.environ.get("HOMENET_PUSHER_TOKEN"))


def _opnsense_write_client() -> httpx.AsyncClient:
    if not opnsense_write_configured():
        raise PushError("OPNsense write credentials are not configured", 503)
    ca = os.environ.get("HOMENET_OPNSENSE_CA_FILE") or os.environ.get("HOMENET_CA_FILE")
    verify = ssl.create_default_context(cafile=ca) if ca else True
    return httpx.AsyncClient(
        base_url=os.environ["HOMENET_OPNSENSE_URL"],
        verify=verify,
        timeout=15,
        trust_env=False,
        auth=(os.environ["HOMENET_OPNSENSE_WRITE_KEY"], os.environ["HOMENET_OPNSENSE_WRITE_SECRET"]),
    )


def _pusher_client() -> httpx.AsyncClient:
    if not pusher_configured():
        raise PushError("Switch pusher service is not configured", 503)
    ca = os.environ.get("HOMENET_PUSHER_CA_FILE") or os.environ.get("HOMENET_CA_FILE")
    verify = ssl.create_default_context(cafile=ca) if ca else True
    return httpx.AsyncClient(
        base_url=os.environ["HOMENET_PUSHER_URL"].rstrip("/"),
        verify=verify,
        timeout=30,
        trust_env=False,
        headers={"Authorization": "Bearer " + os.environ["HOMENET_PUSHER_TOKEN"]},
    )


def default_domain(rows: list[store.Entry]) -> str:
    counts = Counter(
        str(r.data.get("domain") or "").strip()
        for r in rows
        if r.kind == "dns" and r.data.get("domain")
    )
    if counts:
        return counts.most_common(1)[0][0]
    return os.environ.get("HOMENET_DEFAULT_DOMAIN", "int.kotelett.no")


async def get_capabilities(db) -> dict[str, Any]:
    rows = store.entries(db)
    switches: list[dict[str, Any]] = []
    pusher_error: str | None = None
    if pusher_configured():
        try:
            async with _pusher_client() as client:
                resp = await client.get("/switches")
                resp.raise_for_status()
                switches = resp.json().get("switches", [])
        except (httpx.HTTPError, ValueError, OSError) as exc:
            pusher_error = f"Switch pusher unavailable ({type(exc).__name__})"
    return {
        "opnsense_dnsmasq": opnsense_write_configured(),
        "default_domain": default_domain(rows),
        "switches": switches,
        "pusher_configured": pusher_configured(),
        "pusher_error": pusher_error,
    }


def _extract_ip_ranges(rows: list[store.Entry], net: ipaddress.IPv4Network | ipaddress.IPv6Network):
    ranges = []
    for r in rows:
        if r.kind != "pool":
            continue
        try:
            start = ipaddress.ip_address(str(r.data.get("start") or ""))
            end = ipaddress.ip_address(str(r.data.get("end") or ""))
        except ValueError:
            continue
        if start.version == net.version and start in net and end in net and start <= end:
            ranges.append((start, end))
    return ranges


def suggest_next_ip(db, network_id: str) -> dict[str, Any]:
    rows = store.entries(db)
    target = next((r for r in rows if r.id == network_id and r.kind == "network"), None)
    if not target:
        raise PushError(f"Network {network_id} not found", 404)
    cidr = str(target.data.get("cidr") or target.name)
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        raise PushError(f"Invalid network CIDR {cidr}", 422) from exc
    if net.version != 4:
        raise PushError("Automatic IP suggestion currently supports IPv4 subnets", 422)

    used: set[ipaddress.IPv4Address] = set()
    for r in rows:
        candidates: list[Any] = []
        if r.kind in {"reservation", "dns"} and isinstance(r.data.get("ips"), list):
            candidates.extend(r.data["ips"])
        elif r.kind in {"host", "device"}:
            candidates.extend([r.data.get("ip"), r.data.get("reference_ip")])
        elif r.kind == "lease":
            candidates.append(r.data.get("ip"))
        elif r.kind == "network":
            candidates.extend([r.data.get("gateway"), r.data.get("documented_gateway")])
        for raw in candidates:
            if not isinstance(raw, str):
                continue
            cleaned = re.sub(r".*\(|\).*", "", raw).strip()
            try:
                ip_obj = ipaddress.ip_address(cleaned)
                if ip_obj.version == 4 and ip_obj in net:
                    used.add(ip_obj)
            except ValueError:
                pass

    pools = _extract_ip_ranges(rows, net)
    in_pool = lambda addr: any(s <= addr <= e for s, e in pools)

    # Prefer static range starting at .10 (outside DHCP pool), then .2..9, then anywhere free
    hosts = list(net.hosts())
    preferred = [h for h in hosts if int(h) >= int(net.network_address) + 10 and not in_pool(h)]
    fallback_low = [h for h in hosts if int(h) < int(net.network_address) + 10 and not in_pool(h)]
    fallback_pool = [h for h in hosts if in_pool(h)]

    suggested: ipaddress.IPv4Address | None = None
    suggested_in_pool = False
    for candidate in preferred + fallback_low:
        if candidate not in used:
            suggested = candidate
            break
    if suggested is None:
        for candidate in fallback_pool:
            if candidate not in used:
                suggested = candidate
                suggested_in_pool = True
                break

    return {
        "network_id": target.id,
        "cidr": str(net),
        "suggested_ip": str(suggested) if suggested else None,
        "in_dhcp_pool": suggested_in_pool,
        "pools": [{"start": str(s), "end": str(e)} for s, e in pools],
        "used_count": len(used),
    }


def _hosts_fingerprint(hosts: list[dict[str, str]]) -> str:
    return store.digest(json.dumps(hosts, sort_keys=True, separators=(",", ":")))


def _normalize_mac_list(raw: str) -> list[str]:
    if not raw.strip():
        return []
    macs: list[str] = []
    for part in re.split(r"[\s,]+", raw.strip()):
        if not part:
            continue
        norm = store.normalized_mac(part)
        if not norm:
            raise PushError(f"Invalid MAC address: {part}", 422)
        if norm not in macs:
            macs.append(norm)
    return macs


def _normalize_ip_list(raw: str) -> list[str]:
    if not raw.strip():
        return []
    ips: list[str] = []
    for part in re.split(r"[\s,]+", raw.strip()):
        if not part:
            continue
        try:
            norm = str(ipaddress.ip_address(part))
        except ValueError as exc:
            raise PushError(f"Invalid IP address: {part}", 422) from exc
        if norm not in ips:
            ips.append(norm)
    return ips


def _row_to_plan_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "target_kind": row["target_kind"],
        "target_id": row["target_id"],
        "action": row["action"],
        "status": row["status"],
        "actor": row["actor"],
        "created_at": row["created_at"],
        "applied_at": row["applied_at"],
        "fingerprint": row["fingerprint"],
        "desired": json.loads(row["desired_json"]),
        "before": json.loads(row["before_json"]),
        "after": json.loads(row["after_json"]) if row["after_json"] else None,
        "diff": json.loads(row["diff_json"]),
        "warnings": json.loads(row["warnings_json"]),
        "error": row["error"],
    }


def _save_plan(
    db,
    *,
    target_kind: str,
    target_id: str,
    action: str,
    actor: str,
    fingerprint: str,
    desired: dict[str, Any],
    before: dict[str, Any],
    diff: list[DiffLine],
    warnings: list[PushWarning],
) -> dict[str, Any]:
    plan_id = uuid4().hex
    now = store.now()
    db.execute(
        """INSERT INTO push_plans
        (id, target_kind, target_id, action, status, actor, created_at, applied_at,
         fingerprint, desired_json, before_json, after_json, diff_json, warnings_json, error)
        VALUES (?,?,?,?,'planned',?,?,NULL,?,?,?,NULL,?,?,NULL)""",
        (
            plan_id,
            target_kind,
            target_id,
            action,
            actor,
            now,
            fingerprint,
            json.dumps(desired, sort_keys=True),
            json.dumps(before, sort_keys=True),
            json.dumps([d.model_dump() for d in diff]),
            json.dumps([w.model_dump() for w in warnings]),
        ),
    )
    row = db.execute("SELECT * FROM push_plans WHERE id=?", (plan_id,)).fetchone()
    return _row_to_plan_dict(row)


async def plan_opnsense_host(req: OpnsenseHostPlanRequest, actor: str) -> dict[str, Any]:
    router_name = os.environ.get("HOMENET_ROUTER_NAME", "routelord")
    router_id = f"device:{store.key(router_name)}"
    with store.connect() as db:
        rows = store.entries(db)
        fallback_domain = default_domain(rows)

    try:
        async with _opnsense_write_client() as client:
            live_hosts = await opnsense_mod.list_dnsmasq_hosts(client)
    except httpx.HTTPStatusError as exc:
        raise PushError(f"OPNsense rejected read (HTTP {exc.response.status_code})", 502) from exc
    except (httpx.HTTPError, OSError) as exc:
        raise PushError(f"Could not reach OPNsense ({type(exc).__name__})", 502) from exc

    fingerprint = _hosts_fingerprint(live_hosts)
    by_uuid = {h["uuid"]: h for h in live_hosts}

    warnings: list[PushWarning] = []
    diff: list[DiffLine] = []

    if req.action == "delete":
        if not req.uuid or req.uuid not in by_uuid:
            raise PushError("OPNsense Dnsmasq host UUID not found", 404)
        existing = by_uuid[req.uuid]
        before = existing
        desired = {"uuid": req.uuid}
        for field in ("host", "domain", "ip", "hwaddr", "descr"):
            if existing.get(field):
                diff.append(DiffLine(field=field, before=existing[field], after=None))
        warnings.append(PushWarning(
            severity="warn",
            code="delete_host",
            message=f"Deleting {existing['host']}.{existing['domain']} removes its DNS record and DHCP static reservation on OPNsense.",
        ))
    else:
        host = req.host.strip()
        domain = (req.domain.strip() or fallback_domain)
        if not host or not HOSTNAME_RE.fullmatch(host):
            raise PushError("Host name must be a valid DNS label (letters, digits, hyphens; no dots)", 422)
        if not domain or not DOMAIN_RE.fullmatch(domain):
            raise PushError("Domain must be a valid DNS domain name (e.g. int.kotelett.no)", 422)
        ips = _normalize_ip_list(req.ip)
        if not ips:
            raise PushError("At least one valid IP address is required", 422)
        macs = _normalize_mac_list(req.hwaddr)
        descr = req.descr.strip()

        existing: dict[str, str] | None = None
        if req.action == "update":
            if not req.uuid or req.uuid not in by_uuid:
                raise PushError("OPNsense Dnsmasq host UUID not found", 404)
            existing = by_uuid[req.uuid]

        # Collision checks against other live OPNsense hosts
        for other in live_hosts:
            if existing and other["uuid"] == existing["uuid"]:
                continue
            other_ips = set(_normalize_ip_list(other["ip"]))
            other_macs = set(_normalize_mac_list(other["hwaddr"]))
            if dup_ips := (set(ips) & other_ips):
                raise PushError(
                    f"IP {', '.join(sorted(dup_ips))} is already assigned on OPNsense to {other['host']}.{other['domain']}",
                    409,
                )
            if dup_macs := (set(macs) & other_macs):
                raise PushError(
                    f"MAC {', '.join(sorted(dup_macs))} is already reserved on OPNsense for {other['host']}.{other['domain']}",
                    409,
                )

        # Helpful non-blocking warnings
        for mac in macs:
            if oui.is_locally_administered(mac):
                warnings.append(PushWarning(
                    severity="warn",
                    code="private_mac",
                    message=f"MAC {mac} is locally administered (randomized Private Wi-Fi Address). Disable randomized MAC on the device if you want a permanent DHCP reservation.",
                ))
        for raw_ip in ips:
            ip_obj = ipaddress.ip_address(raw_ip)
            for pool in rows:
                if pool.kind != "pool":
                    continue
                try:
                    start = ipaddress.ip_address(str(pool.data.get("start") or ""))
                    end = ipaddress.ip_address(str(pool.data.get("end") or ""))
                except ValueError:
                    continue
                if start.version == ip_obj.version and start <= ip_obj <= end:
                    warnings.append(PushWarning(
                        severity="warn",
                        code="ip_in_dhcp_pool",
                        message=f"IP {raw_ip} falls inside active DHCP dynamic pool {start}–{end}. Static reservations are usually placed outside the dynamic pool.",
                    ))
                    break

        desired = {
            **({"uuid": existing["uuid"]} if existing else {}),
            "host": host,
            "domain": domain,
            "ip": ",".join(ips),
            "hwaddr": ",".join(macs),
            "descr": descr,
        }
        before = existing or {}
        for field in ("host", "domain", "ip", "hwaddr", "descr"):
            bval = before.get(field) or ""
            aval = desired.get(field) or ""
            if bval != aval:
                diff.append(DiffLine(field=field, before=bval or None, after=aval or None))
        if not diff:
            raise PushError("No changes detected compared to live OPNsense Dnsmasq entry", 422)

    with store.connect(write=True) as db:
        return _save_plan(
            db,
            target_kind="opnsense:dnsmasq_host",
            target_id=router_id,
            action=req.action,
            actor=actor,
            fingerprint=fingerprint,
            desired=desired,
            before=before,
            diff=diff,
            warnings=warnings,
        )


def _trace_far_device(rows: list[store.Entry], start_port_id: str) -> store.Entry | None:
    by_id = {r.id: r for r in rows if not r.data.get("retired")}
    start_port = by_id.get(start_port_id)
    if not start_port or not start_port.refs.get("device"):
        return None
    start_device_id = start_port.refs["device"]

    adj: dict[str, list[str]] = {}
    for item in by_id.values():
        if item.kind == "cable" and item.data.get("status") != "planned":
            a, b = item.refs.get("a"), item.refs.get("b")
            if a in by_id and b in by_id:
                adj.setdefault(a, []).append(b)
                adj.setdefault(b, []).append(a)
        elif pt := item.refs.get("pass_through"):
            if pt in by_id:
                adj.setdefault(item.id, []).append(pt)
                adj.setdefault(pt, []).append(item.id)

    visited = {start_port_id}
    queue = deque([start_port_id])
    while queue:
        cur = queue.popleft()
        for nxt in adj.get(cur, ()):
            if nxt in visited:
                continue
            visited.add(nxt)
            node = by_id.get(nxt)
            if not node:
                continue
            far_dev_id = node.refs.get("device")
            if far_dev_id and far_dev_id != start_device_id:
                far_dev = by_id.get(far_dev_id)
                if far_dev and far_dev.kind == "device":
                    return far_dev
            queue.append(nxt)
    return None


async def plan_switch_port_vlan(req: SwitchPortVlanPlanRequest, actor: str) -> dict[str, Any]:
    device = req.device.strip().lower()
    with store.connect() as db:
        rows = store.entries(db)
    vlan_names = {
        int(r.data["tag"]): r.name
        for r in rows
        if r.kind == "vlan" and r.data.get("tag") is not None
    }

    try:
        async with _pusher_client() as client:
            resp = await client.post(
                f"/switches/{device}/port-vlan",
                json={
                    "port": req.port,
                    "pvid": req.pvid,
                    "untagged": req.untagged,
                    "tagged": req.tagged,
                    "dry_run": True,
                    "save": req.save,
                    "vlan_names": vlan_names,
                },
            )
            if resp.status_code >= 400:
                detail = resp.json().get("detail") if resp.headers.get("content-type", "").startswith("application/json") else resp.text
                raise PushError(str(detail or f"Pusher error (HTTP {resp.status_code})"), resp.status_code)
            dry = resp.json()
    except PushError:
        raise
    except (httpx.HTTPError, OSError) as exc:
        raise PushError(f"Could not reach switch pusher ({type(exc).__name__})", 502) from exc

    before = dry["before"]
    after = dry["after"]
    if before == after:
        raise PushError(f"No changes needed — {device} port {req.port} already has this VLAN configuration", 422)

    diff: list[DiffLine] = []
    for field in ("pvid", "untagged", "tagged"):
        if before.get(field) != after.get(field):
            diff.append(DiffLine(field=field, before=before.get(field), after=after.get(field)))

    warnings: list[PushWarning] = []
    port_id = f"port:{device}/{req.port}"
    far_dev = _trace_far_device(rows, port_id)
    had_mgmt = 1 in before.get("untagged", []) or 1 in before.get("tagged", [])
    has_mgmt = 1 in after.get("untagged", []) or 1 in after.get("tagged", [])

    if far_dev is not None:
        role = str(far_dev.data.get("role") or "device").lower()
        if role in {"router", "switch"}:
            warnings.append(PushWarning(
                severity="warn",
                code="uplink_port",
                message=f"Port {req.port} is cabled to {role} {far_dev.name}. Changing trunk VLANs on an inter-switch/router link affects downstream traffic.",
            ))
            if had_mgmt and not has_mgmt:
                warnings.append(PushWarning(
                    severity="danger",
                    code="management_vlan_lockout",
                    message=f"Removing Management VLAN 1 from uplink port {req.port} (toward {far_dev.name}) may permanently cut off management access to {device}!",
                ))
        elif role == "ap":
            if had_mgmt and not has_mgmt:
                warnings.append(PushWarning(
                    severity="warn",
                    code="ap_management_vlan",
                    message=f"Port {req.port} connects to access point {far_dev.name}. Removing VLAN 1 may drop AP management connectivity.",
                ))

    desired = {
        "device": device,
        "port": req.port,
        "pvid": after["pvid"],
        "untagged": after["untagged"],
        "tagged": after["tagged"],
        "save": req.save,
        "operations": dry.get("operations", []),
        "vlan_names": {str(k): v for k, v in vlan_names.items()},
    }
    with store.connect(write=True) as db:
        return _save_plan(
            db,
            target_kind="switch:port_vlan",
            target_id=port_id,
            action="set_vlan",
            actor=actor,
            fingerprint=dry["fingerprint"],
            desired=desired,
            before=before,
            diff=diff,
            warnings=warnings,
        )


def _auto_publish_dataset(db, source: str, records: list[Record], coverage: str | None, at: str) -> None:
    """Publish verified post-push records directly into SQLite so the UI updates immediately."""
    cleaned = [store.strip_imported_location(r.model_copy(deep=True)) for r in records]
    reconciled = sorted(store.validate_records(review.reconcile(db, source, cleaned)), key=lambda r: r.id)
    for item in reconciled:
        if item.kind in {"device", "port", "interface"}:
            values = {k: item.data.pop(k) for k in review.MEASUREMENTS if k in item.data}
            values = {k: v for k, v in values.items() if v is None or isinstance(v, (str, int, float, bool))}
            if values:
                review.put(
                    db,
                    "measurements",
                    (source, item.id),
                    {"dataset": source, "id": item.id, "payload": review.encode(values)},
                )
    db.execute("DELETE FROM records WHERE dataset=?", (source,))
    for item in reconciled:
        store.insert(db, source, item, at)
    db.execute(
        "UPDATE proposals SET status='superseded', resolved_at=? WHERE source=? AND status='pending' AND kind='capture'",
        (at, source),
    )
    db.execute(
        """INSERT INTO sources(id, status, attempted_at, collected_at, detail, interval_seconds, coverage, origin)
        VALUES (?, 'ok', ?, ?, NULL, NULL, ?, 'collector')
        ON CONFLICT(id) DO UPDATE SET status='ok', attempted_at=excluded.attempted_at,
        collected_at=excluded.collected_at, detail=NULL, coverage=COALESCE(excluded.coverage, sources.coverage)""",
        (source, at, at, coverage),
    )
    fp = store.digest(review.encode([r.model_dump(mode="json") for r in reconciled]))
    db.execute("INSERT OR REPLACE INTO capture_watermarks VALUES (?,?,?)", (source, at, fp))


async def apply_plan(plan_id: str, req: ApplyPlanRequest, actor: str) -> dict[str, Any]:
    with store.connect() as db:
        row = db.execute("SELECT * FROM push_plans WHERE id=?", (plan_id,)).fetchone()
        if not row:
            raise PushError("Push plan not found", 404)
        plan = _row_to_plan_dict(row)

    if plan["status"] != "planned":
        raise PushError(f"Push plan is already {plan['status']}", 409)
    created = datetime.fromisoformat(plan["created_at"])
    if datetime.now(UTC) - created.replace(tzinfo=created.tzinfo or UTC) > timedelta(seconds=PLAN_TTL_SECONDS):
        with store.connect(write=True) as db:
            db.execute("UPDATE push_plans SET status='expired' WHERE id=?", (plan_id,))
        raise PushError("Push plan expired (older than 10 minutes); please generate a fresh plan", 409)
    if req.fingerprint != plan["fingerprint"]:
        raise PushError("Plan fingerprint mismatch; please review the latest plan", 409)

    warnings = plan["warnings"]
    if warnings and not req.acknowledge_warnings:
        raise PushError("Review and acknowledge the warnings before applying", 422)
    if any(w.get("severity") == "danger" for w in warnings) and not req.allow_dangerous:
        raise PushError("Dangerous uplink/management VLAN warning requires explicit confirmation", 422)

    lock_key = f"{plan['target_kind']}:{plan['target_id'].split('/')[0]}"
    async with _lock_for(lock_key):
        try:
            if plan["target_kind"] == "opnsense:dnsmasq_host":
                after, refresh_source, refresh_records, refresh_cov = await _apply_opnsense_host(plan)
            elif plan["target_kind"] == "switch:port_vlan":
                after, refresh_source, refresh_records, refresh_cov = await _apply_switch_port_vlan(plan)
            else:
                raise PushError(f"Unsupported push target {plan['target_kind']}", 422)
        except PushError as exc:
            with store.connect(write=True) as db:
                db.execute(
                    "UPDATE push_plans SET status='failed', error=? WHERE id=?",
                    (str(exc), plan_id),
                )
                store.audit(db, actor, "push-failed", plan["target_id"], json.dumps(plan["before"]), json.dumps({"error": str(exc)}))
            raise
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            with store.connect(write=True) as db:
                db.execute(
                    "UPDATE push_plans SET status='failed', error=? WHERE id=?",
                    (msg[:400], plan_id),
                )
                store.audit(db, actor, "push-failed", plan["target_id"], json.dumps(plan["before"]), json.dumps({"error": msg[:400]}))
            raise PushError(f"Push failed: {msg[:200]}", 502) from exc

        at = store.now()
        with store.connect(write=True) as db:
            db.execute(
                "UPDATE push_plans SET status='applied', applied_at=?, after_json=?, error=NULL WHERE id=?",
                (at, json.dumps(after, sort_keys=True), plan_id),
            )
            if refresh_source and refresh_records is not None:
                _auto_publish_dataset(db, refresh_source, refresh_records, refresh_cov, at)
            store.audit(
                db,
                actor,
                f"push:{plan['target_kind']}:{plan['action']}",
                plan["target_id"],
                json.dumps(plan["before"], sort_keys=True),
                json.dumps(after, sort_keys=True),
            )
            updated = db.execute("SELECT * FROM push_plans WHERE id=?", (plan_id,)).fetchone()
            return _row_to_plan_dict(updated)


async def _apply_opnsense_host(plan: dict[str, Any]):
    router_name = os.environ.get("HOMENET_ROUTER_NAME", "routelord")
    desired = plan["desired"]
    action = plan["action"]
    try:
        async with _opnsense_write_client() as client:
            live_hosts = await opnsense_mod.list_dnsmasq_hosts(client)
            if _hosts_fingerprint(live_hosts) != plan["fingerprint"]:
                raise PushError("OPNsense Dnsmasq hosts changed since this plan was created; please re-plan", 409)

            if action == "create":
                new_uuid = await opnsense_mod.add_dnsmasq_host(
                    client,
                    host=desired["host"],
                    domain=desired["domain"],
                    ip=desired["ip"],
                    hwaddr=desired.get("hwaddr", ""),
                    descr=desired.get("descr", ""),
                )
                target_uuid = new_uuid
            elif action == "update":
                target_uuid = desired["uuid"]
                await opnsense_mod.update_dnsmasq_host(
                    client,
                    target_uuid,
                    host=desired["host"],
                    domain=desired["domain"],
                    ip=desired["ip"],
                    hwaddr=desired.get("hwaddr", ""),
                    descr=desired.get("descr", ""),
                )
            elif action == "delete":
                target_uuid = desired["uuid"]
                await opnsense_mod.delete_dnsmasq_host(client, target_uuid)
            else:
                raise PushError(f"Unsupported action {action}", 422)

            await opnsense_mod.reconfigure_dnsmasq(client)

            # Read back live hosts to verify & refresh Homenet inventory
            post_hosts = await opnsense_mod.list_dnsmasq_hosts(client)
            by_uuid = {h["uuid"]: h for h in post_hosts}
            if action == "delete":
                if target_uuid in by_uuid:
                    raise PushError("Verification failed: host still present on OPNsense after delete", 502)
                after: dict[str, Any] = {"deleted_uuid": target_uuid}
            else:
                verified = by_uuid.get(target_uuid)
                if not verified:
                    raise PushError("Verification failed: host not found on OPNsense after save", 502)
                after = verified

            dataset = await opnsense_mod.opnsense(client, "hosts", router_name)
            return after, "opnsense:hosts", dataset.records, dataset.coverage
    except PushError:
        raise
    except opnsense_mod.OpnsenseWriteError as exc:
        raise PushError(str(exc), 422) from exc
    except httpx.HTTPStatusError as exc:
        raise PushError(f"OPNsense API returned HTTP {exc.response.status_code}", 502) from exc
    except (httpx.HTTPError, OSError) as exc:
        raise PushError(f"OPNsense communication failed ({type(exc).__name__})", 502) from exc


async def _apply_switch_port_vlan(plan: dict[str, Any]):
    desired = plan["desired"]
    device = desired["device"]
    vlan_names = {int(k): v for k, v in desired.get("vlan_names", {}).items()}
    try:
        async with _pusher_client() as client:
            resp = await client.post(
                f"/switches/{device}/port-vlan",
                json={
                    "port": desired["port"],
                    "pvid": desired["pvid"],
                    "untagged": desired["untagged"],
                    "tagged": desired["tagged"],
                    "dry_run": False,
                    "expected_fingerprint": plan["fingerprint"],
                    "save": desired.get("save", True),
                    "vlan_names": vlan_names,
                },
            )
            if resp.status_code >= 400:
                detail = resp.json().get("detail") if resp.headers.get("content-type", "").startswith("application/json") else resp.text
                raise PushError(str(detail or f"Switch push failed (HTTP {resp.status_code})"), resp.status_code)
            result = resp.json()
    except PushError:
        raise
    except (httpx.HTTPError, OSError) as exc:
        raise PushError(f"Switch pusher communication failed ({type(exc).__name__})", 502) from exc

    source = "horaco:ports" if device == "horaco" else f"hasivo:{device}:ports"
    records = [Record.model_validate(r) for r in (result.get("records") or [])]
    after = {
        **result["after"],
        "saved": result.get("saved", False),
        "verified": result.get("verified", False),
        "operations": result.get("operations", []),
    }
    return after, source, records, result.get("coverage")


async def create_rollback_plan(applied_plan_id: str, actor: str) -> dict[str, Any]:
    with store.connect() as db:
        row = db.execute("SELECT * FROM push_plans WHERE id=?", (applied_plan_id,)).fetchone()
        if not row:
            raise PushError("Applied push plan not found", 404)
        original = _row_to_plan_dict(row)
    if original["status"] != "applied":
        raise PushError("Only applied push plans can be rolled back", 409)

    if original["target_kind"] == "opnsense:dnsmasq_host":
        before = original["before"]
        after = original["after"] or {}
        if original["action"] == "create":
            return await plan_opnsense_host(
                OpnsenseHostPlanRequest(action="delete", uuid=after.get("uuid")),
                actor,
            )
        if original["action"] == "update":
            return await plan_opnsense_host(
                OpnsenseHostPlanRequest(
                    action="update",
                    uuid=before.get("uuid"),
                    host=before.get("host", ""),
                    domain=before.get("domain", ""),
                    ip=before.get("ip", ""),
                    hwaddr=before.get("hwaddr", ""),
                    descr=before.get("descr", ""),
                ),
                actor,
            )
        if original["action"] == "delete":
            return await plan_opnsense_host(
                OpnsenseHostPlanRequest(
                    action="create",
                    host=before.get("host", ""),
                    domain=before.get("domain", ""),
                    ip=before.get("ip", ""),
                    hwaddr=before.get("hwaddr", ""),
                    descr=before.get("descr", ""),
                ),
                actor,
            )
    if original["target_kind"] == "switch:port_vlan":
        before = original["before"]
        desired = original["desired"]
        return await plan_switch_port_vlan(
            SwitchPortVlanPlanRequest(
                device=desired["device"],
                port=desired["port"],
                pvid=before.get("pvid"),
                untagged=before.get("untagged", []),
                tagged=before.get("tagged", []),
                save=True,
            ),
            actor,
        )
    raise PushError("Unsupported rollback target", 422)


def list_history(db, limit: int = 100) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT * FROM push_plans ORDER BY created_at DESC LIMIT ?",
        (max(1, min(limit, 500)),),
    ).fetchall()
    return [_row_to_plan_dict(row) for row in rows]
