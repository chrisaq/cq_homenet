import ipaddress
import re
from dataclasses import dataclass, field

from . import models as store
from .models import Observation, Record


class Unsupported(Exception):
    pass


class PartialCapture(ValueError):
    pass


@dataclass
class Dataset:
    records: list[Record] = field(default_factory=list)
    observations: list[Observation] = field(default_factory=list)
    coverage: str | None = None


async def read(client, path, **params):
    response = await client.get(path, params=params)
    if response.status_code in {404, 405, 501}:
        raise Unsupported(path)
    response.raise_for_status()
    return response.json()


async def pages(client, path, *, unifi=False):
    index, result, expected = 0, [], None
    for _ in range(1000):
        query = {"offset": index, "limit": 100} if unifi else {"current": index + 1, "rowCount": 100}
        data = await read(client, path, **query)
        rows = data["data" if unifi else "rows"]
        total = int(data["totalCount" if unifi else "total"])
        if expected is None:
            expected = total
        if (not isinstance(rows, list) or total != expected or total < 0
                or (not rows and len(result) < total) or len(result) + len(rows) > total):
            raise PartialCapture("Incomplete or inconsistent source page")
        if rows and result and rows == result[-len(rows):]:
            raise PartialCapture("Repeated source page")
        result.extend(rows)
        if len(result) == total:
            return result
        index += len(rows) if unifi else 1
    raise PartialCapture("Source pagination limit exceeded")


def first(row, *keys):
    return next((row[key] for key in keys if row.get(key) not in (None, "")), None)


def address(value):
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def subnet(ip, mask):
    try:
        return str(ipaddress.ip_interface(f"{ip}/{mask}").network)
    except ValueError:
        return None


def switch_port_name(label):
    match = re.fullmatch(r"(?:0/|g|gi|ge|port[ -]?)([1-9]\d*)", label, re.I)
    return match[1] if match else label


def port_id(device, name):
    return f"port:{store.key(device)}/{store.key(name)}"


def see(row, method, *, attachment=None):
    mac = first(row, "macAddress", "hwaddr", "mac", "ether", "lladdr", "macaddr")
    if isinstance(mac, str) and store.normalized_mac(mac):
        return Observation(mac=mac, method=method,
                           ip=address(first(row, "ipAddress", "address", "ip", "ipaddr")),
                           name=first(row, "hostname", "name"), attachment=attachment)
    return None


