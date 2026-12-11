#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["cq-homenet-tools"]
# [tool.uv.sources]
# cq-homenet-tools = { path = "..", editable = true }
# ///
"""Read inventory from the ten-port HORACO firmware 7.3.3."""
from html import unescape
import os
import re
import time

import httpx

from homenet_tools.device import PartialCapture
from homenet_tools.hasivo import (
    HasivoConflictError,
    HasivoWriteError,
    normalize_tables as normalize_switch_tables,
    vlan_state_fingerprint,
)


def rows(page):
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", page, re.I | re.S):
        cells = re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row, re.I | re.S)
        yield [" ".join(unescape(re.sub(r"<[^>]+>", " ", cell)).split()) for cell in cells]


def portset(text):
    result = set()
    for part in text.split(","):
        if not part.strip():
            continue
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part.strip())
        if not match:
            raise PartialCapture("HORACO returned an invalid member port range")
        first = int(match[1])
        last = int(match[2] or match[1])
        if not 1 <= first <= last <= 10:
            raise PartialCapture("HORACO member range is outside the ten managed ports")
        result.update(range(first, last + 1))
    return result


def parse_running_config_pvids(cfg_page: str) -> dict[int, int]:
    """Extract per-port PVID from HORACO currentCfgFile running config HTML."""
    text = unescape(re.sub(r"<br\s*/?>", "\n", cfg_page, flags=re.I))
    text = re.sub(r"<[^>]+>", "", text)
    pvids: dict[int, int] = {}
    current_port: int | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if m := re.fullmatch(r"interface\s+(?:ge|xe)1/(\d+)", line, re.I):
            current_port = int(m[1])
            pvids.setdefault(current_port, 1)
            continue
        if line == "!":
            current_port = None
            continue
        if current_port is None:
            continue
        if m := re.fullmatch(r"switchport\s+access\s+vlan\s+(\d+)", line, re.I):
            pvids[current_port] = int(m[1])
        elif m := re.fullmatch(r"switchport\s+trunk\s+native\s+vlan\s+(\d+)", line, re.I):
            pvids[current_port] = int(m[1])
        elif m := re.fullmatch(r"switchport\s+hybrid\s+pvid\s+vlan\s+(\d+)", line, re.I):
            pvids[current_port] = int(m[1])
    return pvids


def port_tables(port_page, vlan_page, cfg_page=None):
    ports = {}
    for cells in rows(port_page):
        if len(cells) != 9 or not cells[1].isdigit():
            continue
        number = int(cells[1])
        status = cells[3]
        ports[number] = {"state": cells[5], "link": "Down" if status == "---" else "Up",
                         "speed": status.split("/")[0], "pvid": None}
    vlans = {}
    for cells in rows(vlan_page):
        if len(cells) != 5 or not cells[0].isdigit():
            continue
        members = re.fullmatch(r"\[U\]\s*:\s*(.*?)\s*\[T\]\s*:\s*(.*)", cells[3])
        if not members:
            raise PartialCapture("HORACO VLAN member columns were incomplete")
        vlans[int(cells[0])] = {"untagged": portset(members[1]), "tagged": portset(members[2])}
    cfg_pvids = parse_running_config_pvids(cfg_page) if cfg_page else {}
    for number, port in ports.items():
        if number in cfg_pvids:
            port["pvid"] = cfg_pvids[number]
        else:
            untagged_vids = sorted(vid for vid, v in vlans.items() if number in v["untagged"])
            if len(untagged_vids) == 1:
                port["pvid"] = untagged_vids[0]
    return {"ports": ports, "vlans": vlans}


def mac_rows(page):
    text = unescape(page)
    count = re.search(r"Total\s+of\s+Entry\s+(\d+)", text)
    entries = re.findall(r"(?:^|>)\s*\d+[^\S\r\n]+(\d+)[^\S\r\n]+(?:ge|xe)1/(\d+)"
                         r"[^\S\r\n]+([0-9a-f.:-]{12,17})[^\S\r\n]+\d+[^\S\r\n]+\d+"
                         r"\s*<br\s*/?>", text, re.I | re.M)
    if not count or len(entries) != int(count[1]):
        raise PartialCapture("HORACO forwarding table did not match the displayed entry count")
    if any(not 1 <= int(port) <= 10 for _, port, _ in entries):
        raise PartialCapture("HORACO forwarding table referenced an unsupported port")
    return {"macs": [{"vlan": vlan, "port": port, "mac": mac} for vlan, port, mac in entries]}


def normalize_tables(dataset, tables):
    if dataset == "ports":
        tables = {**tables, "port_count": 10}
        if any(any(key not in port for key in ("pvid", "state", "link"))
               for port in tables["ports"].values()):
            raise PartialCapture("HORACO port response omitted configuration or link state")
    result = normalize_switch_tables("horaco", dataset, tables)
    result.coverage = result.coverage.replace("Hasivo", "HORACO")
    return result


def encode_vlan_bitmask(vids) -> str:
    """Encode VLAN IDs into HORACO firmware 7.3.3 JavaScript Array bitmask format."""
    cleaned = sorted({int(v) for v in vids})
    if not cleaned:
        return ""
    max_suffix = max(v // 32 for v in cleaned)
    buckets: list[int | None] = [None] * (max_suffix + 1)
    for vid in cleaned:
        suffix, bit = divmod(vid, 32)
        buckets[suffix] = (buckets[suffix] or 0) | (1 << bit)
    parts: list[str] = []
    for val in buckets:
        if val is None:
            parts.append("")
        else:
            signed = val if val < 0x80000000 else val - 0x100000000
            parts.append(str(signed))
    return ",".join(parts)


def interface_name(port_number: int) -> str:
    if not 1 <= int(port_number) <= 10:
        raise ValueError("HORACO port must be between 1 and 10")
    return f"ge1-{port_number}" if port_number <= 8 else f"xe1-{port_number}"


def _horaco_client():
    host = os.environ.get("HOMENET_HORACO_HOST", "10.1.0.8")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("HORACO requires a management hostname or IPv4 address")
    password = os.environ["HOMENET_HORACO_PASSWORD"]
    user = os.environ.get("HOMENET_HORACO_USER", "admin")
    return httpx.Client(base_url=f"http://{host}", auth=(user, password), trust_env=False,
                        follow_redirects=False, timeout=10)


def _port_vlan_view(port_number: int, tables: dict) -> dict:
    port_entry = tables["ports"].get(port_number, {})
    vlans = tables["vlans"]
    return {
        "pvid": port_entry.get("pvid"),
        "untagged": sorted(vid for vid, v in vlans.items() if port_number in v["untagged"]),
        "tagged": sorted(vid for vid, v in vlans.items() if port_number in v["tagged"]),
    }


def read_switch_state(*, attempts: int = 3, retry_delay: float = 2.0, client_factory=None) -> dict:
    for attempt in range(1, max(1, attempts) + 1):
        try:
            with (client_factory() if client_factory else _horaco_client()) as client:
                def page(name, **filters):
                    r = client.get("/protected/webPage.do", params={"pageName": name, **filters})
                    r.raise_for_status()
                    return r.text
                tables = port_tables(page("portCfg"), page("vlanStatic"), page("currentCfgFile"))
                fp = vlan_state_fingerprint(tables["ports"], tables["vlans"])
                return {
                    "device": "horaco",
                    "port_count": 10,
                    "fingerprint": fp,
                    "ports": {str(p): _port_vlan_view(p, tables) for p in sorted(tables["ports"])},
                    "vlans": {
                        str(vid): {
                            "name": "",
                            "untagged": sorted(v["untagged"]),
                            "tagged": sorted(v["tagged"]),
                        }
                        for vid, v in sorted(tables["vlans"].items())
                    },
                }
        except (httpx.TransportError, OSError, TimeoutError):
            if attempt >= attempts:
                raise
            time.sleep(retry_delay)


def apply_port_vlan(
    port_number: int,
    *,
    pvid: int | None,
    untagged: list[int],
    tagged: list[int],
    dry_run: bool = False,
    expected_fingerprint: str | None = None,
    save: bool = True,
    client_factory=None,
) -> dict:
    if not 1 <= int(port_number) <= 10:
        raise ValueError("HORACO port must be between 1 and 10")
    untagged_list = sorted({int(v) for v in untagged})
    tagged_list = sorted({int(v) for v in tagged})
    if len(untagged_list) > 1:
        raise ValueError("An 802.1Q port can have at most one untagged VLAN")
    if set(untagged_list) & set(tagged_list):
        raise ValueError("A VLAN cannot be both untagged and tagged on the same port")
    all_vids = untagged_list + tagged_list
    if not all_vids:
        raise ValueError("Select at least one untagged or tagged VLAN")
    if any(v < 1 or v > 4094 for v in all_vids):
        raise ValueError("VLAN IDs must be between 1 and 4094")
    effective_pvid = int(pvid) if pvid is not None else (untagged_list[0] if untagged_list else tagged_list[0])
    if effective_pvid not in all_vids:
        raise ValueError("PVID must be one of the port's untagged or tagged VLANs")
    if not untagged_list:
        raise ValueError("HORACO firmware 7.3.3 requires a default/native untagged VLAN (PVID) on each port")

    with (client_factory() if client_factory else _horaco_client()) as client:
        def page(name, **filters):
            r = client.get("/protected/webPage.do", params={"pageName": name, **filters})
            r.raise_for_status()
            return r.text

        tables = port_tables(page("portCfg"), page("vlanStatic"), page("currentCfgFile"))
        fp = vlan_state_fingerprint(tables["ports"], tables["vlans"])
        if expected_fingerprint and fp != expected_fingerprint:
            raise HasivoConflictError(
                "Live configuration on horaco changed since this plan was created; re-plan before applying."
            )

        before = _port_vlan_view(port_number, tables)
        after = {"pvid": effective_pvid, "untagged": untagged_list, "tagged": tagged_list}
        missing_vlans = [vid for vid in all_vids if vid not in tables["vlans"] and vid != 1]
        iface = interface_name(port_number)

        operations: list[str] = []
        if missing_vlans:
            operations.append(f"vlanStatic(create={','.join(map(str, missing_vlans))})")
        if not tagged_list and untagged_list == [effective_pvid]:
            mode_page = "vlanAccessPort"
            mode_params = {
                "applyChanges": "1",
                "ssiSelectedPortIndex": str(port_number),
                "ssiInterfaceName": iface,
                "ssiPvid": encode_vlan_bitmask([effective_pvid]),
                "rfc2674q_dot1qVlanIndexMultiple": encode_vlan_bitmask([effective_pvid]),
            }
            operations.append(f"vlanAccessPort(port={port_number}, vlan={effective_pvid})")
        elif untagged_list == [effective_pvid]:
            mode_page = "vlanTrunkPort"
            mode_params = {
                "applyChanges": "1",
                "ssiSelectedPortIndex": str(port_number),
                "ssiInterfaceName": iface,
                "ssiPvid": encode_vlan_bitmask([effective_pvid]),
                "ssiTaggedVlan": encode_vlan_bitmask(tagged_list),
            }
            operations.append(f"vlanTrunkPort(port={port_number}, pvid={effective_pvid}, tagged={tagged_list})")
        else:
            mode_page = "vlanHybridPort"
            mode_params = {
                "applyChanges": "1",
                "ssiSelectedPortIndex": str(port_number),
                "ssiInterfaceName": iface,
                "ssiPvid": encode_vlan_bitmask([effective_pvid]),
                "ssiTaggedVlan": encode_vlan_bitmask(tagged_list),
                "ssiUntaggedVlan": encode_vlan_bitmask(untagged_list),
            }
            operations.append(
                f"vlanHybridPort(port={port_number}, pvid={effective_pvid}, untagged={untagged_list}, tagged={tagged_list})"
            )

        changed_vlans = sorted(
            (set(before["untagged"]) ^ set(after["untagged"]))
            | (set(before["tagged"]) ^ set(after["tagged"]))
            | set(missing_vlans)
        )
        if save:
            operations.append("currentCfgFile(save)")

        if dry_run:
            return {
                "device": "horaco",
                "port": port_number,
                "fingerprint": fp,
                "before": before,
                "after": after,
                "changed_vlans": changed_vlans,
                "operations": operations,
                "saved": False,
                "verified": False,
                "records": None,
            }

        if missing_vlans:
            page(
                "vlanStatic",
                applyChanges="1",
                deleteRowStatus="",
                rfc2674q_dot1qVlanIndex=",".join(str(v) for v in missing_vlans),
            )
        page(mode_page, **mode_params)
        if save:
            page("currentCfgFile", applyChanges="1")

        verify_tables = port_tables(page("portCfg"), page("vlanStatic"), page("currentCfgFile"))
        verified_port = _port_vlan_view(port_number, verify_tables)
        if verified_port != after:
            raise HasivoWriteError(
                f"Post-write verification failed on horaco port {port_number}: expected {after}, got {verified_port}"
            )
        dataset = normalize_tables("ports", verify_tables)
        return {
            "device": "horaco",
            "port": port_number,
            "fingerprint": vlan_state_fingerprint(verify_tables["ports"], verify_tables["vlans"]),
            "before": before,
            "after": verified_port,
            "changed_vlans": changed_vlans,
            "operations": operations,
            "saved": bool(save),
            "verified": True,
            "records": [r.model_dump(mode="json") for r in dataset.records],
            "coverage": dataset.coverage,
        }


def capture_device(dataset, *, attempts=3, retry_delay=2.0):
    for attempt in range(1, max(1, attempts) + 1):
        try:
            with _horaco_client() as client:
                def page(name, **filters):
                    response = client.get("/protected/webPage.do", params={"pageName": name, **filters})
                    response.raise_for_status()
                    return response.text

                if dataset == "fdb":
                    return normalize_tables(dataset, mac_rows(page("macTable", applyChanges="0",
                                             ssiMacTablePort="0", ssiMacTableVlan="0", apply="Display")))
                return normalize_tables(dataset, port_tables(page("portCfg"), page("vlanStatic"), page("currentCfgFile")))
        except (httpx.TransportError, OSError, TimeoutError):
            if attempt >= attempts:
                raise
            time.sleep(retry_delay)


def main():
    from homenet_tools.commands import main as run
    run("horaco")


if __name__ == "__main__":
    main()
