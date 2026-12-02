import ipaddress
import re
from pathlib import Path

from .store import key, normalized_mac, record


def cells(line):
    return [part.strip().strip("*") for part in line.strip().strip("|").split("|")]


def seed(root):
    network = root / "network"
    if not network.is_dir():
        network = root / "Homelab" / "network"
    items = {}

    def add(kind, name, identifier=None, *, refs=None, **data):
        item = record(kind, name, identifier, refs=refs, **data)
        items[item.id] = item
        return item.id

    for label in ("House", "Garage"):
        add("location", label)
    devices = {
        "routelord": ("router", "house"), "edgeswitch1": ("switch", "house"),
        "edgerouterx": ("switch", "house"), "hasivo-dc": ("switch", "house"),
        "hasivo-cave": ("switch", "garage"), "horaco": ("switch", "garage"),
        "u7-livingroom": ("ap", "house"), "u7-bedroom": ("ap", "house"),
        "u7-garage": ("ap", "garage"), "wifi1": ("ap", "house"), "wificave": ("ap", "garage"),
    }
    region = ""
    for line in (network / "devices.md").read_text().splitlines():
        if line.startswith("## "):
            region = line[3:]
        columns = cells(line)
        if len(columns) < 3 or region.startswith(("❓", "Resolved", "WireGuard")):
            continue
        try:
            address = str(ipaddress.ip_address(columns[0].strip("`")))
        except ValueError:
            continue
        hostname = columns[1].strip("`")
        if hostname.startswith("gw-") or hostname == "unifi":
            continue
        mac = normalized_mac(columns[2].split(" ")[0].strip("`"))
        notes = columns[4] if len(columns) > 4 else None
        detail = dict(reference_ip=address, notes=notes)
        if mac:
            detail["macs"] = [mac]
        if hostname in devices:
            role, location = devices[hostname]
            add("device", hostname, refs={"location": f"location:{location}"}, role=role, **detail)
        else:
            add("host", hostname, **detail)
    for hostname, (role, location) in devices.items():
        if f"device:{hostname}" not in items:
            add("device", hostname, refs={"location": f"location:{location}"}, role=role)

    for line in (network / "index.md").read_text().splitlines():
        columns = cells(line)
        if len(columns) != 5:
            continue
        tag, label, cidr, gateway, description = columns
        try:
            cidr = str(ipaddress.ip_network(cidr.strip("`")))
        except ValueError:
            continue
        refs = {}
        if tag == "native / 1" or tag.isdigit():
            tag = int(tag.rsplit(" ", 1)[-1])
            refs["vlan"] = add("vlan", label, str(tag), tag=tag, notes=description)
        add("network", label, cidr, refs=refs, cidr=cidr,
            documented_gateway=gateway, notes=description)
    for cidr, title in (("10.1.7.0/24", "Legacy phone subnet"), ("10.100.0.0/24", "WireGuard tunnel")):
        add("network", title, cidr, cidr=cidr)

    def port(device, number, **data):
        identifier = f"{device}/{number}"
        parent = f"device:{device}" if f"device:{device}" in items else f"host:{device}"
        if parent not in items:
            parent = add("device", device)
        identity = f"port:{key(identifier)}"
        if identity in items:
            items[identity].data.update(data)
            return identity
        return add("port", str(number), identifier, refs={"device": parent}, **data)

    panel = add("panel", "House patch panel", "house", refs={"location": "location:house"})
    section = ""
    for line in (network / "patch-panel.md").read_text().splitlines():
        if line.startswith("## "):
            section = line[3:]
        cols = cells(line)
        if len(cols) < 2 or not cols[0].isdigit():
            continue
        number, note = cols[:2]
        if section == "Patch panel":
            front = add("port", number, f"panel/house/{number}/front", refs={"panel": panel},
                        side="front", label=note if note != "—" else "")
            rear = add("port", number, f"panel/house/{number}/rear", refs={"panel": panel, "pass_through": front},
                       side="rear", label=note if note != "—" else "")
            if note != "—":
                end = add("jack", note, f"house/{number}", location_hint=note)
                if number == "4":
                    end = add("jack", f"{note} rear", f"house/{number}/rear",
                              refs={"pass_through": end}, side="rear")
                add("cable", f"Panel {number} to {note}", f"panel/house/{number}", refs={"a": rear, "b": end},
                    status="documented")
        elif switch := {"Hasivo DC": "hasivo-dc", "Hasivo Garage": "hasivo-cave",
                         "HORACO Garage": "horaco", "House EdgeSwitch": "edgeswitch1"}.get(section):
            port(switch, number, notes=note, documented_link=cols[2] if len(cols) > 2 else None)

    for number in range(1, 27):
        port("edgeswitch1", str(number), port_number=number,
             medium="SFP" if number > 24 else "RJ45", port_inventory="Model specification")

    connections = [
        ("routelord", "ix0", "hasivo-dc", "5"), ("hasivo-dc", "6", "hasivo-cave", "6"),
        ("hasivo-dc", "4", "edgeswitch1", "19"), ("hasivo-cave", "1", "horaco", "8"),
        ("hasivo-dc", "2", "u7-livingroom", "eth0"), ("hasivo-dc", "3", "u7-bedroom", "eth0"),
        ("hasivo-cave", "4", "u7-garage", "eth0"),
    ]
    for a, ap, b, bp in connections:
        add("cable", f"{a} {ap} to {b} {bp}", f"{a}/{ap}-{b}/{bp}",
            refs={"a": port(a, ap), "b": port(b, bp)},
            status="documented")
    if "jack:house/4/rear" in items:
        add("cable", "EdgeSwitch 4 to panel 4 front", "edgeswitch1/4-panel/house/4/front",
            refs={"a": port("edgeswitch1", "4"), "b": "port:panel/house/4/front"}, status="documented")
        endpoint = port("edgerouterx", "unverified-uplink", status="Socket unverified")
        items[endpoint].name = "Port unverified"
        add("cable", "Living-room wall jack to EdgeRouter X", "house/4-edgerouterx/unverified-uplink",
            refs={"a": "jack:house/4", "b": endpoint}, status="documented")
    return list(items.values())
