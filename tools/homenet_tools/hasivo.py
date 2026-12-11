#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["cq-homenet-tools[hasivo]"]
# [tool.uv.sources]
# cq-homenet-tools = { path = "..", editable = true }
# ///
"""Bridge to an explicitly selected installation of cq_hasivo."""
import json
import os
import re
import sys
import time
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

from homenet_tools.device import Dataset, PartialCapture
from homenet_tools.models import Observation, digest, normalized_mac, record


class HasivoAccessError(ValueError):
    pass


class HasivoConflictError(ValueError):
    pass


class HasivoWriteError(ValueError):
    pass


def load_switch_driver():
    loader = SourceFileLoader("cq_hasivo_driver", os.environ["HOMENET_HASIVO_DRIVER"])
    driver = module_from_spec(spec_from_loader(loader.name, loader))
    sys.modules[loader.name] = driver
    try:
        loader.exec_module(driver)
    finally:
        sys.modules.pop(loader.name, None)
    return driver


def capture_device(device, dataset, *, attempts=3, retry_delay=2.0):
    driver = load_switch_driver()
    config = driver.load_inventory()[device]
    try:
        user, password = driver.credentials(config)
    except (OSError, ValueError) as exc:
        raise HasivoAccessError("Configured Hasivo credentials are unavailable") from exc
    for attempt in range(1, max(1, attempts) + 1):
        switch = driver.HasivoSwitch(device, config["host"], user, password, dry_run=True)
        try:
            if dataset == "fdb":
                return normalize_tables(device, dataset, switch.fetch_mac_table())
            return normalize_tables(device, dataset, {"ports": switch.fetch_ports(),
                                                      "vlans": switch.fetch_vlans(), "port_count": switch.nports})
        except (OSError, TimeoutError):
            if attempt >= attempts:
                raise
            time.sleep(retry_delay)
        finally:
            switch.s.close()


def normalize_tables(device, dataset, tables):
    if dataset == "fdb":
        return Dataset(observations=[
            Observation(mac=mac, method="fdb", vlan=int(row["vlan"]),
                        attachment=f"port:{device}/{row['port']}")
            for row in tables["macs"]
            if (mac := normalized_mac(row["mac"])) and str(row["port"]).isdigit()
        ], coverage="Hasivo learned MAC table")
    ports = {int(number): port for number, port in tables["ports"].items()}
    vlans = {int(tag): vlan for tag, vlan in tables["vlans"].items()}
    if set(ports) != set(range(1, tables["port_count"] + 1)) or not vlans:
        raise PartialCapture("Incomplete port or VLAN table")
    records = [record("device", device, role="switch")]
    for number, port in sorted(ports.items()):
        speed = str(port.get("speed") or "").upper()
        rate = re.fullmatch(r"(\d+(?:\.\d+)?)([MG])", speed)
        speed_mbps = int(float(rate[1]) * (1000 if rate[2] == "G" else 1)) if rate else None
        records.append(record("port", str(number), f"{device}/{number}", refs={"device": f"device:{device}"},
                              status=port.get("link"), speed_mbps=speed_mbps,
                              pvid=port.get("pvid"), admin_status=port.get("state"),
                              tagged=sorted(vid for vid, value in vlans.items() if number in value["tagged"]),
                              untagged=sorted(vid for vid, value in vlans.items() if number in value["untagged"])))
    return Dataset(records, coverage="Hasivo port and VLAN tables")


def vlan_state_fingerprint(ports: dict, vlans: dict) -> str:
    canonical = {
        "ports": {str(int(k)): ports[k].get("pvid") for k in sorted(ports, key=int)},
        "vlans": {
            str(int(vid)): {
                "untagged": sorted(int(p) for p in vlans[vid].get("untagged", ())),
                "tagged": sorted(int(p) for p in vlans[vid].get("tagged", ())),
            }
            for vid in sorted(vlans, key=int)
        },
    }
    return digest(json.dumps(canonical, sort_keys=True, separators=(",", ":")))


def _port_vlan_view(port_number: int, ports: dict, vlans: dict) -> dict:
    port_entry = ports.get(port_number) or ports.get(str(port_number)) or {}
    untagged = sorted(int(vid) for vid, v in vlans.items() if port_number in set(v.get("untagged", ())))
    tagged = sorted(int(vid) for vid, v in vlans.items() if port_number in set(v.get("tagged", ())))
    pvid = port_entry.get("pvid")
    return {
        "pvid": int(pvid) if pvid is not None and str(pvid).isdigit() else None,
        "untagged": untagged,
        "tagged": tagged,
    }


def _open_switch(device: str, *, dry_run: bool):
    driver = load_switch_driver()
    inventory = driver.load_inventory()
    if device not in inventory:
        raise HasivoAccessError(f"Switch {device} is not configured in CQ_HASIVO_CONFIG")
    config = inventory[device]
    try:
        user, password = driver.credentials(config)
    except (OSError, ValueError) as exc:
        raise HasivoAccessError("Configured Hasivo credentials are unavailable") from exc
    return driver, driver.HasivoSwitch(device, config["host"], user, password, dry_run=dry_run)


def read_switch_state(device: str, *, attempts: int = 3, retry_delay: float = 2.0) -> dict:
    for attempt in range(1, max(1, attempts) + 1):
        _, switch = _open_switch(device, dry_run=True)
        try:
            ports = switch.fetch_ports()
            vlans = switch.fetch_vlans()
            fp = vlan_state_fingerprint(ports, vlans)
            port_views = {str(p): _port_vlan_view(p, ports, vlans) for p in sorted(int(k) for k in ports)}
            return {
                "device": device,
                "port_count": switch.nports,
                "fingerprint": fp,
                "ports": port_views,
                "vlans": {
                    str(int(vid)): {
                        "name": str(v.get("name") or ""),
                        "untagged": sorted(int(p) for p in v.get("untagged", ())),
                        "tagged": sorted(int(p) for p in v.get("tagged", ())),
                    }
                    for vid, v in sorted(vlans.items(), key=lambda kv: int(kv[0]))
                },
            }
        except (OSError, TimeoutError):
            if attempt >= attempts:
                raise
            time.sleep(retry_delay)
        finally:
            switch.s.close()


def apply_port_vlan(
    device: str,
    port_number: int,
    *,
    pvid: int | None,
    untagged: list[int],
    tagged: list[int],
    dry_run: bool = False,
    expected_fingerprint: str | None = None,
    save: bool = True,
    vlan_names: dict[int, str] | None = None,
    switch_factory=None,
) -> dict:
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
    if effective_pvid < 1 or effective_pvid > 4094:
        raise ValueError("PVID must be between 1 and 4094")
    if effective_pvid not in all_vids:
        raise ValueError("PVID must be one of the port's untagged or tagged VLANs")

    if switch_factory is not None:
        switch = switch_factory(dry_run=dry_run)
    else:
        _, switch = _open_switch(device, dry_run=dry_run)

    try:
        if not 1 <= int(port_number) <= switch.nports:
            raise ValueError(f"Port {port_number} is outside 1..{switch.nports} for {device}")
        ports = switch.fetch_ports()
        vlans = switch.fetch_vlans()
        fp = vlan_state_fingerprint(ports, vlans)
        if expected_fingerprint and fp != expected_fingerprint:
            raise HasivoConflictError(
                f"Live configuration on {device} changed since this plan was created; re-plan before applying."
            )

        before = _port_vlan_view(port_number, ports, vlans)
        names = vlan_names or {}
        working = {
            int(vid): {
                "name": str(v.get("name") or names.get(int(vid), "")),
                "untagged": {int(p) for p in v.get("untagged", ())},
                "tagged": {int(p) for p in v.get("tagged", ())},
            }
            for vid, v in vlans.items()
        }
        for vid in all_vids:
            if vid not in working:
                working[vid] = {"name": str(names.get(vid, f"VLAN{vid}")), "untagged": set(), "tagged": set()}

        changed_vlans: list[int] = []
        for vid in sorted(working):
            entry = working[vid]
            want = "u" if vid in untagged_list else ("t" if vid in tagged_list else None)
            cur = "u" if port_number in entry["untagged"] else ("t" if port_number in entry["tagged"] else None)
            if want == cur:
                continue
            entry["untagged"].discard(port_number)
            entry["tagged"].discard(port_number)
            if want == "u":
                entry["untagged"].add(port_number)
            elif want == "t":
                entry["tagged"].add(port_number)
            changed_vlans.append(vid)

        accept_code = 0 if untagged_list else 1  # 0=all, 1=tag-only
        pvid_changed = before["pvid"] != effective_pvid or bool(changed_vlans)
        operations = [f"write_vlan({vid})" for vid in changed_vlans]
        if pvid_changed:
            operations.append(f"set_pvid(port={port_number}, pvid={effective_pvid}, accept={'all' if accept_code == 0 else 'tag-only'})")
        if save and operations:
            operations.append("save()")

        after = {"pvid": effective_pvid, "untagged": untagged_list, "tagged": tagged_list}
        if dry_run:
            return {
                "device": device,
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

        for vid in changed_vlans:
            entry = working[vid]
            switch.write_vlan(vid, entry["name"], entry["untagged"], entry["tagged"])
        if pvid_changed:
            switch.set_pvid([port_number], effective_pvid, accept_code)
        if save and operations:
            switch.save()

        verify_ports = switch.fetch_ports()
        verify_vlans = switch.fetch_vlans()
        verified_port = _port_vlan_view(port_number, verify_ports, verify_vlans)
        if verified_port != after:
            raise HasivoWriteError(
                f"Post-write verification failed on {device} port {port_number}: expected {after}, got {verified_port}"
            )
        dataset = normalize_tables(
            device,
            "ports",
            {"ports": verify_ports, "vlans": verify_vlans, "port_count": switch.nports},
        )
        return {
            "device": device,
            "port": port_number,
            "fingerprint": vlan_state_fingerprint(verify_ports, verify_vlans),
            "before": before,
            "after": verified_port,
            "changed_vlans": changed_vlans,
            "operations": operations,
            "saved": bool(save and operations),
            "verified": True,
            "records": [r.model_dump(mode="json") for r in dataset.records],
            "coverage": dataset.coverage,
        }
    finally:
        if hasattr(switch, "s"):
            switch.s.close()


def main():
    from homenet_tools.commands import main as run
    run("hasivo")


if __name__ == "__main__":
    main()
