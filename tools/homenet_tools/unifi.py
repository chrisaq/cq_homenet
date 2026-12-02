#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["cq-homenet-tools"]
# [tool.uv.sources]
# cq-homenet-tools = { path = "..", editable = true }
# ///
from homenet_tools.device import Dataset, first, pages, see

from homenet_tools import models as store
from homenet_tools.models import record


async def unifi(client, name, site):
    base = f"/integration/v1/sites/{site}"
    if name == "clients":
        rows = await pages(client, f"{base}/clients", unifi=True)
        observations = []
        for row in rows:
            if str(row.get("type", "")).upper() == "VPN":
                continue
            uplink = first(row, "uplinkDeviceId", "accessPointId")
            if (item := see(row, "wifi", attachment=f"device:unifi/{uplink}" if uplink else None)):
                observations.append(item)
        return Dataset(observations=observations, coverage="UniFi connected clients; attachment when reported")
    if name == "ssids":
        rows = await pages(client, f"{base}/wifi/broadcasts", unifi=True)
        networks = await pages(client, f"{base}/networks", unifi=True)
        tags = {row["id"]: row["vlanId"] for row in networks if row.get("vlanId") is not None}
        items = []
        for row in rows:
            network_id = row.get("networkId") or (row.get("network") or {}).get("networkId")
            refs = {"vlan": f"vlan:{tags[network_id]}"} if network_id in tags else {}
            items.append(record("ssid", row["name"], f"{site}/{row['id']}", refs=refs,
                                enabled=row.get("enabled")))
        return Dataset(items)
    rows = await pages(client, f"{base}/devices", unifi=True)
    items = []
    for row in rows:
        name = row.get("name") or row["id"]
        mac = store.normalized_mac(row.get("macAddress"))
        model = row.get("model") or ""
        role = "ap" if "accessPoint" in row.get("features", []) or model.startswith(("UAP", "U6", "U7")) else "unifi"
        items.append(record("device", name, f"unifi/{row['id']}",
                            controller_id=row["id"], model=model, role=role,
                            status=row.get("state"), ip=row.get("ipAddress"), macs=[mac] if mac else []))
    return Dataset(items, coverage=f"{len(items)} adopted devices")


def main():
    from homenet_tools.commands import main as run
    run("unifi")


if __name__ == "__main__":
    main()
