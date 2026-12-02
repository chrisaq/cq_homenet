#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["cq-homenet-tools[hasivo]"]
# [tool.uv.sources]
# cq-homenet-tools = { path = "..", editable = true }
# ///
"""Read-only bridge to an explicitly selected installation of cq_hasivo."""
import os
import re
import sys
import time
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

from homenet_tools.device import Dataset, PartialCapture
from homenet_tools.models import Observation, normalized_mac, record


class HasivoAccessError(ValueError):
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


def main():
    from homenet_tools.commands import main as run
    run("hasivo")


if __name__ == "__main__":
    main()
