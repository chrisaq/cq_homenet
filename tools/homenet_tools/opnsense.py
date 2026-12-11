#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["cq-homenet-tools"]
# [tool.uv.sources]
# cq-homenet-tools = { path = "..", editable = true }
# ///
import csv
import io
import ipaddress
import re

from homenet_tools.device import Dataset, PartialCapture, address, first, pages, port_id, read, see, subnet

from homenet_tools import models as store
from homenet_tools.models import record


def interfaces(data, router):
    if not isinstance(data, dict) or not data:
        raise ValueError("Expected nonempty interface map")
    items = [record("device", router, role="router")]
    networks = {}
    for name, row in data.items():
        if not isinstance(row, dict):
            raise ValueError("Invalid interface row")
        if_name = first(row, "if", "name", "device") or name
        if isinstance(if_name, dict):
            raise ValueError("Invalid interface name")
        identifier = f"{router}/{if_name}"
        refs = {"device": f"device:{store.key(router)}"}
        vlan_details = row.get("vlan") or {}
        parent = first(row, "vlan_parent", "parent") or first(vlan_details, "parent", "parent_interface", "if")
        vlan = first(row, "vlan_tag", "tag") or first(vlan_details, "tag", "vlan_tag")
        if not vlan and (match := re.fullmatch(r"vlan0*(\d+)", str(if_name))):
            vlan = int(match[1])
        if parent:
            refs["parent"] = port_id(router, parent)
        if str(vlan).isdigit() and 1 <= int(vlan) <= 4094:
            refs["vlan"] = f"vlan:{vlan}"
        values = {}
        interface_addresses = []
        for family in ("ipv4", "ipv6"):
            for row_address in row.get(family, []):
                ip = first(row_address, "ipaddr", "ip", "address")
                mask = first(row_address, "subnetbits", "prefixlen", "prefix", "subnet")
                cidr = subnet(ip, mask)
                if not cidr or not address(ip):
                    continue
                ip_value = ipaddress.ip_address(ip)
                if not (ip_value.is_link_local or ip_value.is_loopback or ip_value.is_unspecified):
                    if ip not in interface_addresses:
                        interface_addresses.append(ip)
                    values.setdefault(cidr, ip)
        description = first(row, "descr", "description") or if_name
        items.append(record("interface", description, identifier, refs=refs, os_name=if_name,
                            addresses=interface_addresses, status=row.get("status")))
        mac = store.normalized_mac(row.get("macaddr"))
        physical = row.get("is_physical")
        physical = (physical in (True, "1", "true") if physical is not None else
                    bool(mac and not parent and not str(if_name).startswith(("vlan", "lo", "wg", "enc"))))
        if physical:
            items.append(record("port", if_name, identifier, refs={"device": refs["device"]},
                                status=row.get("status"), **({"macs": [mac]} if mac else {})))
        for cidr, ip in values.items():
            network = record("network", cidr, refs={
                "gateway_interface": f"interface:{store.key(identifier)}",
                **({"vlan": refs["vlan"]} if "vlan" in refs else {}),
            }, cidr=cidr, gateway=ip)
            if cidr not in networks or "vlan" in refs:
                networks[cidr] = network
    return Dataset(items + list(networks.values()))


def firewall_rows(rows, alias=False):
    kind = "alias" if alias else "rule"
    items = []
    for index, row in enumerate(rows):
        uid = row["uuid"]
        name = first(row, "description", "descr", "name") or uid
        fields = ("type", "content", "enabled", "description") if alias else (
            "action", "interface", "direction", "protocol", "ipprotocol", "source_net", "source_port",
            "destination_net", "destination_port", "enabled", "disabled", "quick", "log",
            "floating", "sequence", "category", "gateway", "source_not", "destination_not",
        )
        values = {field: row[field] for field in fields if field in row}
        if not alias:
            values["position"] = index
        items.append(record(kind, name, f"opnsense/{uid}", **values))
    return Dataset(items, coverage="OPNsense API-visible configuration")


def legacy_firewall(document, count):
    document = document.lstrip("\ufeff")
    header = document.partition("\n")[0]
    reader = csv.DictReader(io.StringIO(document, newline=""), delimiter=";" if ";" in header else ",")
    expected = {"@uuid", "action", "interface", "direction", "source_net", "destination_net"}
    if not expected.issubset(reader.fieldnames or ()):
        raise PartialCapture("Unexpected legacy firewall export columns")
    rows = list(reader)
    if len(rows) != count or any(None in row or any(value is None for value in row.values()) for row in rows):
        raise PartialCapture("Legacy firewall CSV did not match the reported rule count")
    if any(not row["@uuid"].strip() for row in rows) or len({row["@uuid"] for row in rows}) != count:
        raise PartialCapture("Legacy rule identities are missing or duplicated")
    dataset = firewall_rows([{**row, "uuid": "legacy/" + row["@uuid"]} for row in rows])
    dataset.coverage = f"Legacy filter rules, migration CSV ({count} rules)"
    return dataset


async def capture_legacy_firewall(client):
    response = await read(client, "/api/firewall/migration/count_rules")
    count = response["count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise PartialCapture("Invalid legacy rule count")
    if count == 0:
        return Dataset(coverage="Legacy filter rules, router reports zero rules")
    export = await client.get("/api/firewall/migration/download_rules")
    export.raise_for_status()
    return legacy_firewall(export.text, count)


def legacy_source_nat(document, count):
    document = document.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(document, newline=""), delimiter=";" if ";" in document.partition("\n")[0] else ",")
    required = {"@uuid", "enabled", "interface", "ipprotocol", "target", "nonat"}
    if not required.issubset(reader.fieldnames or ()):
        raise PartialCapture("Unexpected legacy source NAT export columns")
    rows = list(reader)
    if len(rows) != count or any(None in row or None in row.values() for row in rows):
        raise PartialCapture("Incomplete legacy source NAT export")
    identifiers = [row["@uuid"] for row in rows if row["@uuid"]]
    if len(set(identifiers)) != len(identifiers):
        raise PartialCapture("Duplicate legacy source NAT identities")
    return rows


async def source_nat_rules(client):
    rules = await pages(client, "/api/firewall/source_nat/search_rule")
    legacy = await read(client, "/api/firewall/migration/count_outbound")
    count = legacy["count"]
    if type(count) is not int or count < 0:
        raise PartialCapture("Invalid legacy source NAT count")
    if count:
        export = await client.get("/api/firewall/migration/download_outbound")
        export.raise_for_status()
        rules.extend(legacy_source_nat(export.text, count))
    return rules


def internet_egress(routes, config, gateways, nat, rules, router):
    if not isinstance(routes, list) or any(not isinstance(row, dict) for row in routes):
        raise PartialCapture("Invalid running route table")
    settings = nat["filter"]
    mode_options = (settings.get("general") or settings.get("settings", {}).get("nat", {}))["snat_mode"]
    mode = next((key for key, option in mode_options.items()
                 if isinstance(option, dict) and option.get("selected") in (1, "1", True)), None)         if isinstance(mode_options, dict) else mode_options
    if mode == "":
        mode = "disabled"
    if mode not in {"automatic", "hybrid", "advanced", "disabled"}:
        raise PartialCapture("Unknown source NAT mode")

    assignments = {}
    for row in gateways:
        if row.get("interface") and row.get("if"):
            assignments.setdefault(row["interface"], set()).add(row["if"])
    for os_name, row in config.items():
        if isinstance(row, dict):
            for alias_key in ("identifier", "descr", "description"):
                alias = row.get(alias_key)
                if isinstance(alias, str) and alias:
                    assignments.setdefault(alias, set()).add(os_name)
    items = {}
    for route in routes:
        if route.get("destination") not in {"default", "0.0.0.0/0", "::/0"}:
            continue
        for hop in route.get("_children") or [route]:
            name = hop.get("netif")
            proto = hop.get("proto", route.get("proto"))
            family = {"ipv4": 4, "ipv6": 6, "inet": 4, "inet6": 6}.get(proto)
            row = config.get(name)
            if not family or not isinstance(row, dict) or not hop.get("gateway"):
                raise PartialCapture("Default route could not be mapped to an interface")
            addresses = sorted({ip for item in row.get(f"ipv{family}", [])
                                if (ip := address(first(item, "ipaddr", "ip", "address")))
                                and ipaddress.ip_address(ip).version == family
                                and not ipaddress.ip_address(ip).is_link_local})
            targets = set()
            unresolved = False
            for rule in rules if family == 4 and mode != "disabled" else []:
                if rule.get("enabled") not in (1, "1", True) or rule.get("ipprotocol") not in {None, "", "inet"}:
                    continue
                selectors = {s.strip() for s in str(rule.get("interface") or "").split(",") if s.strip()}
                mapped = set().union(*(assignments.get(selector, {selector}) for selector in selectors)) if selectors else set()
                if name not in mapped:
                    continue
                target = rule.get("target")
                if rule.get("nonat") in (1, "1", True):
                    unresolved = True
                elif rule.get("is_automatic") or target in {"", None, "interface", "(interface)"}:
                    if len(addresses) == 1:
                        targets.add(addresses[0])
                    else:
                        unresolved = True
                elif (ip := address(target)) and ipaddress.ip_address(ip).version == family:
                    targets.add(ip)
                else:
                    unresolved = True
            status = ("not_applicable" if family == 6 else "disabled" if mode == "disabled" else
                      "unresolved" if unresolved else "multiple" if len(targets) > 1 else
                      "resolved" if targets else "undefined")
            identifier = f"{router}/ipv{family}/{name}/{store.digest(str(hop['gateway']))[:12]}"
            items[identifier] = record(
                "egress", f"Internet · IPv{family} via {name}", identifier,
                refs={"device": f"device:{store.key(router)}",
                      "interface": f"interface:{store.key(router)}/{store.key(name)}"},
                family=family, next_hop=hop["gateway"], wan_addresses=addresses,
                nat_mode=mode, nat_status=status, nat_addresses=sorted(targets),
            )
    return Dataset(list(items.values()), coverage="Running default routes and outbound NAT rules")


async def opnsense(client, name, router):
    if name == "legacy-firewall":
        return await capture_legacy_firewall(client)
    if name == "egress":
        return internet_egress(
            await read(client, "/api/diagnostics/interface/get_routes"),
            await read(client, "/api/diagnostics/interface/get_interface_config"),
            await pages(client, "/api/routing/settings/search_gateway"),
            await read(client, "/api/firewall/source_nat/get"),
            await source_nat_rules(client),
            router,
        )
    if name == "interfaces":
        return interfaces(await read(client, "/api/diagnostics/interface/get_interface_config"), router)
    if name == "vlans":
        rows = await pages(client, "/api/interfaces/vlan_settings/search_item")
        return Dataset([
            record("vlan", first(row, "descr", "description") or f"VLAN {row['tag']}",
                   str(row["tag"]), tag=int(row["tag"]), refs={
                       "parent": port_id(router, row["if"])
                   } if isinstance(row.get("if"), str) and row["if"] else {},
                   interface=row.get("vlanif"))
            for row in rows
        ])
    if name in {"rules", "aliases"}:
        path = "/api/firewall/filter/search_rule" if name == "rules" else "/api/firewall/alias/search_item"
        return firewall_rows(await pages(client, path), alias=name == "aliases")
    if name in {"arp", "ndp", "leases"}:
        endpoint = {"arp": "/api/diagnostics/interface/search_arp",
                    "ndp": "/api/diagnostics/interface/search_ndp",
                    "leases": "/api/dnsmasq/leases/search"}[name]
        rows = await pages(client, endpoint)
        observations = [item for row in rows if (item := see(row, "lease" if name == "leases" else name))]
        items = []
        if name == "leases":
            for row in rows:
                ip = address(first(row, "ip", "address", "ipaddr"))
                if ip:
                    items.append(record("lease", first(row, "hostname", "name") or ip, ip,
                                        ip=ip, expires=first(row, "expires", "expiry", "expire"),
                                        mac=first(row, "hwaddr", "mac", "ether")))
        return Dataset(items, observations)
    path = "/api/dnsmasq/settings/search_range" if name == "pools" else "/api/dnsmasq/settings/search_host"
    items = []
    for row in await pages(client, path):
        uid = row["uuid"]
        if name == "pools":
            start, end = first(row, "start_addr", "start"), first(row, "end_addr", "end")
            items.append(record("pool", f"{start} – {end}", uid, start=start, end=end,
                                interface=row.get("interface"), lease_time=row.get("lease_time")))
        else:
            hostname = first(row, "host", "hostname", "name") or uid
            ips = [ip for raw in re.split(r"[ ,]+", str(first(row, "ip", "address") or ""))
                   if (ip := address(raw))]
            macs = [mac for raw in re.split(r"[ ,]+", str(first(row, "hwaddr", "mac") or ""))
                    if (mac := store.normalized_mac(raw))]
            device_key = store.key(hostname)
            refs = {"host": f"host:{device_key}"}
            if macs:
                items.append(record("reservation", hostname, uid, refs=refs, ips=ips, macs=macs))
                items.append(record("host", hostname, device_key, macs=macs))
            items.append(record("dns", hostname, uid, hostname=hostname, domain=row.get("domain"),
                                ips=ips, refs=refs if macs else {}))
    if name == "hosts":
        hosts = {}
        for item in items:
            if item.kind == "host":
                host = hosts.setdefault(item.id, item)
                host.data["macs"] = sorted(set(host.data["macs"] + item.data["macs"]))
        items = [item for item in items if item.kind != "host"] + list(hosts.values())
    return Dataset(items)


def main():
    from homenet_tools.commands import main as run
    run("opnsense")


class OpnsenseWriteError(ValueError):
    """Raised when OPNsense rejects a Dnsmasq host mutation or reconfigure."""


def normalize_dnsmasq_host_row(row: dict) -> dict[str, str]:
    raw_macs = [
        mac for part in re.split(r"[ ,]+", str(first(row, "hwaddr", "mac") or ""))
        if (mac := store.normalized_mac(part))
    ]
    raw_ips = [
        ip for part in re.split(r"[ ,]+", str(first(row, "ip", "address") or ""))
        if (ip := address(part))
    ]
    return {
        "uuid": str(row.get("uuid") or ""),
        "host": str(first(row, "host", "hostname", "name") or "").strip(),
        "domain": str(row.get("domain") or "").strip(),
        "ip": ",".join(raw_ips),
        "hwaddr": ",".join(raw_macs),
        "descr": str(first(row, "descr", "description") or "").strip(),
    }


async def list_dnsmasq_hosts(client) -> list[dict[str, str]]:
    rows = await pages(client, "/api/dnsmasq/settings/search_host")
    normalized = [normalize_dnsmasq_host_row(row) for row in rows if row.get("uuid")]
    return sorted(normalized, key=lambda item: (item["host"].lower(), item["domain"].lower(), item["uuid"]))


def _check_opnsense_result(payload: object, expected: set[str], action: str) -> dict:
    if not isinstance(payload, dict):
        raise OpnsenseWriteError(f"Unexpected OPNsense response for {action}")
    result = str(payload.get("result") or payload.get("status") or "").strip().lower()
    if result in expected:
        return payload
    validations = payload.get("validations")
    if isinstance(validations, dict) and validations:
        details = "; ".join(f"{k}: {v}" for k, v in validations.items())
        raise OpnsenseWriteError(f"OPNsense validation failed for {action}: {details}")
    raise OpnsenseWriteError(f"OPNsense rejected {action} (result={result or 'unknown'})")


async def add_dnsmasq_host(
    client,
    *,
    host: str,
    domain: str,
    ip: str,
    hwaddr: str = "",
    descr: str = "",
) -> str:
    payload = {"host": {"host": host, "domain": domain, "ip": ip, "hwaddr": hwaddr, "descr": descr}}
    response = await client.post("/api/dnsmasq/settings/add_host", json=payload)
    response.raise_for_status()
    body = _check_opnsense_result(response.json(), {"saved"}, "add_host")
    uid = str(body.get("uuid") or "").strip()
    if not uid:
        raise OpnsenseWriteError("OPNsense saved host without returning a UUID")
    return uid


async def update_dnsmasq_host(
    client,
    uuid: str,
    *,
    host: str,
    domain: str,
    ip: str,
    hwaddr: str = "",
    descr: str = "",
) -> None:
    payload = {"host": {"host": host, "domain": domain, "ip": ip, "hwaddr": hwaddr, "descr": descr}}
    response = await client.post(f"/api/dnsmasq/settings/set_host/{uuid}", json=payload)
    response.raise_for_status()
    _check_opnsense_result(response.json(), {"saved"}, f"set_host/{uuid}")


async def delete_dnsmasq_host(client, uuid: str) -> None:
    response = await client.post(f"/api/dnsmasq/settings/del_host/{uuid}", json={})
    response.raise_for_status()
    _check_opnsense_result(response.json(), {"deleted"}, f"del_host/{uuid}")


async def reconfigure_dnsmasq(client) -> None:
    response = await client.post("/api/dnsmasq/service/reconfigure", json={})
    response.raise_for_status()
    _check_opnsense_result(response.json(), {"ok", "reconfigured", "saved"}, "service/reconfigure")


if __name__ == "__main__":
    main()
