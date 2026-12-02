#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["cq-homenet-tools"]
# [tool.uv.sources]
# cq-homenet-tools = { path = "..", editable = true }
# ///
import asyncio
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from homenet_tools import models as store
from homenet_tools.device import Dataset, PartialCapture, Unsupported, port_id, switch_port_name

from homenet_tools.models import Observation, record


MIB = {
    "names": ".1.3.6.1.2.1.31.1.1.1.1",
    "admin": ".1.3.6.1.2.1.2.2.1.7",
    "oper": ".1.3.6.1.2.1.2.2.1.8",
    "speed": ".1.3.6.1.2.1.31.1.1.1.15",
    "bridge": ".1.3.6.1.2.1.17.1.4.1.2",
    "pvid": ".1.3.6.1.2.1.17.7.1.4.5.1.1",
    "egress": ".1.3.6.1.2.1.17.7.1.4.3.1.2",
    "untagged": ".1.3.6.1.2.1.17.7.1.4.3.1.4",
    "fdb": ".1.3.6.1.2.1.17.7.1.2.2.1.2",
    "vlan_fdb": ".1.3.6.1.2.1.17.7.1.4.2.1.3",
    "lldp": ".1.0.8802.1.1.2.1.4.1.1.9",
    "lldp_port": ".1.0.8802.1.1.2.1.4.1.1.7",
}


def physical_port(label):
    if match := re.fullmatch(r"(?:sfp[ -]?)([12])", label, re.I):
        return str(24 + int(match[1]))
    if match := re.fullmatch(r"(?:1/0/)([1-9]\d*)", label):
        return match[1]
    return switch_port_name(label)


async def snmp_tables(host, names):
    settings = {key: os.environ.get(f"HOMENET_SNMP_{env}") for key, env in {
        "defSecurityName": "USER", "defAuthPassphrase": "AUTH", "defPrivPassphrase": "PRIV"
    }.items()}
    for value in settings.values():
        if not value or not re.fullmatch(r"[^\s\"\\#]+", value):
            raise ValueError("SNMP credentials are missing or contain unsupported characters")
    privacy = os.environ.get("HOMENET_SNMP_PRIVACY", "AES")
    if privacy not in {"AES", "DES"}:
        raise ValueError("Unsupported SNMPv3 privacy protocol")
    settings.update(defVersion="3", defSecurityLevel="authPriv", defAuthType="SHA", defPrivType=privacy)
    with TemporaryDirectory(prefix="homenet-snmp-") as directory:
        config = Path(directory) / "snmp.conf"
        config.write_text("".join(f"{key} {value}\n" for key, value in settings.items()))
        result = {}
        for name in names:
            oid = MIB[name]
            proc = await asyncio.create_subprocess_exec(
                "snmpbulkwalk", "-On", "-Ox" if name in {"egress", "untagged"} else "-Oq",
                "-r", "1", "-t", "2", host, oid,
                env={**os.environ, "SNMPCONFPATH": directory},
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                output, _ = await asyncio.wait_for(proc.communicate(), 20)
            except (TimeoutError, asyncio.CancelledError):
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
                raise
            if proc.returncode:
                raise ValueError(f"SNMP request failed for {name}")
            parsed = {}
            current_key = None
            for line in output.decode(errors="replace").splitlines():
                match = re.match(r"(\.\d[\d.]+)\s+(?:=\s+(?:Hex-STRING:|STRING:)\s*)?(.*)", line)
                if match:
                    if not match[1].startswith(oid + "."):
                        current_key = None
                        continue
                    value = match[2].strip().strip('"')
                    if value.startswith(("No Such", "No more", "End of")):
                        current_key = None
                        continue
                    current_key = match[1][len(oid) + 1:]
                    parsed[current_key] = value
                elif current_key is not None and line.strip():
                    parsed[current_key] = f"{parsed[current_key]} {line.strip().strip('\"')}".strip()
            result[name] = parsed
        return result


def bit_ports(value):
    bitmap = bytes.fromhex(value)
    return {index * 8 + bit + 1 for index, byte in enumerate(bitmap)
            for bit in range(8) if byte & (0x80 >> bit)}


async def edgeswitch(target, name):
    switch = os.environ.get("HOMENET_SWITCH_NAME", "edgeswitch1")
    requested = {
        "ports": ("names", "admin", "oper", "speed", "bridge", "pvid", "egress", "untagged"),
        "neighbors": ("names", "bridge", "lldp", "lldp_port"),
        "fdb": ("names", "bridge", "fdb", "vlan_fdb"),
    }[name]
    return normalize_tables(await snmp_tables(target, requested), name, switch)


def normalize_tables(data, name, switch):
    switch_key = store.key(switch)
    if name == "neighbors":
        if not data.get("lldp"):
            return Dataset(coverage="LLDP table empty or unavailable")
        labels = data.get("names", {})
        bridge = data.get("bridge", {})
        items = []
        for index, value in data["lldp"].items():
            parts = index.split(".")
            if len(parts) < 3:
                continue
            local_num = parts[1]
            label = labels.get(bridge.get(local_num, local_num))
            refs = {"device": f"device:{switch_key}"}
            if label:
                refs["observed_neighbor"] = port_id(switch, physical_port(label))
            elif local_num.isdigit():
                refs["observed_neighbor"] = port_id(switch, local_num)
            items.append(record("neighbor", value.strip() or "Unnamed LLDP neighbor", f"{switch}/{index}",
                                refs=refs, local_port_number=local_num,
                                remote_port=data.get("lldp_port", {}).get(index)))
        return Dataset(items)
    labels = data["names"]
    if not labels:
        raise Unsupported("IF-MIB ifName")
    bridge = data["bridge"]
    if name == "fdb":
        observations = []
        vlans = {}
        for index, value in data["vlan_fdb"].items():
            vlans.setdefault(value, set()).add(int(index.split(".")[-1]))
        for index, value in data["fdb"].items():
            parts = index.split(".")
            if len(parts) != 7 or value not in bridge:
                continue
            mac = ":".join(f"{int(part):02x}" for part in parts[1:])
            if label := labels.get(bridge[value]):
                tags = vlans.get(parts[0], set())
                observations.append(Observation(mac=mac, method="fdb", vlan=next(iter(tags)) if len(tags) == 1 else None,
                                                attachment=port_id(switch, physical_port(label))))
        return Dataset(observations=observations, coverage="Q-BRIDGE learned MACs when available")
    items = [record("device", switch, role="switch")]
    bridge_by_index = {value: int(index) for index, value in bridge.items()}
    egress = {int(index.split(".")[-1]): bit_ports(value) for index, value in data["egress"].items()}
    untagged = {int(index.split(".")[-1]): bit_ports(value) for index, value in data["untagged"].items()}
    ports = [(index, label, physical_port(label)) for index, label in labels.items()]
    expected_count = os.environ.get("HOMENET_SWITCH_PORTS")
    if expected_count and expected_count.isdigit():
        expected = {str(number) for number in range(1, int(expected_count) + 1)}
    elif switch_key == "edgeswitch1":
        expected = {str(number) for number in range(1, 27)}
    else:
        expected = None
    if expected is not None:
        ports = [(index, label, number) for index, label, number in ports if number in expected]
        if len(ports) != len(expected) or {number for _, _, number in ports} != expected:
            raise PartialCapture(f"Expected {len(expected)} physical ports, found {len(ports)}")
    for index, label, number in ports:
        bport = bridge_by_index.get(index)
        tagged = sorted(vlan for vlan, members in egress.items()
                        if bport in members and bport not in untagged.get(vlan, set()))
        native = sorted(vlan for vlan, members in untagged.items()
                        if bport in members and bport in egress.get(vlan, set()))
        medium = "SFP" if number in {"25", "26"} else "RJ45"
        port_name = f"SFP {int(number) - 24}" if switch_key == "edgeswitch1" and medium == "SFP" else label
        values = {"medium": medium} if switch_key == "edgeswitch1" else {}
        items.append(record("port", port_name, f"{switch}/{number}", refs={"device": f"device:{switch_key}"},
                            **values, port_number=int(number) if number.isdigit() else None,
                            if_name=label, if_index=index, status=data["oper"].get(index),
                            admin_status=data["admin"].get(index), speed_mbps=data["speed"].get(index),
                            pvid=data["pvid"].get(str(bport)), tagged=tagged if egress else None,
                            untagged=native if untagged else None))
    return Dataset(items, coverage="IF-MIB with available Q-BRIDGE VLAN tables")


def main():
    from homenet_tools.commands import main as run
    run("edgeswitch")


if __name__ == "__main__":
    main()
