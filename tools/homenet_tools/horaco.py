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
from homenet_tools.hasivo import normalize_tables as normalize_switch_tables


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


def port_tables(port_page, vlan_page):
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


def capture_device(dataset, *, attempts=3, retry_delay=2.0):
    host = os.environ.get("HOMENET_HORACO_HOST", "10.1.0.8")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("HORACO requires a management hostname or IPv4 address")
    password = os.environ["HOMENET_HORACO_PASSWORD"]
    user = os.environ.get("HOMENET_HORACO_USER", "admin")

    for attempt in range(1, max(1, attempts) + 1):
        try:
            with httpx.Client(base_url=f"http://{host}", auth=(user, password), trust_env=False,
                              follow_redirects=False, timeout=10) as client:
                def page(name, **filters):
                    response = client.get("/protected/webPage.do", params={"pageName": name, **filters})
                    response.raise_for_status()
                    return response.text

                if dataset == "fdb":
                    return normalize_tables(dataset, mac_rows(page("macTable", applyChanges="0",
                                             ssiMacTablePort="0", ssiMacTableVlan="0", apply="Display")))
                return normalize_tables(dataset, port_tables(page("portCfg"), page("vlanStatic")))
        except (httpx.TransportError, OSError, TimeoutError):
            if attempt >= attempts:
                raise
            time.sleep(retry_delay)


def main():
    from homenet_tools.commands import main as run
    run("horaco")


if __name__ == "__main__":
    main()
