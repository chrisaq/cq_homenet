"""Offline IEEE OUI (MAC address vendor/producer) lookup."""

from __future__ import annotations

from functools import lru_cache
import gzip
from pathlib import Path
import re

_HEX_ONLY = re.compile(r"[^0-9A-Fa-f]")


@lru_cache(maxsize=1)
def _oui_table() -> dict[str, str]:
    path = Path(__file__).with_name("oui.tsv.gz")
    if not path.is_file():
        return {}
    table: dict[str, str] = {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            prefix, sep, vendor = line.rstrip("\n").partition("\t")
            if sep and len(prefix) == 6 and vendor:
                table[prefix] = vendor
    return table


def _hex_digits(value: str) -> str:
    return _HEX_ONLY.sub("", value or "").upper()


def is_locally_administered(mac: str) -> bool:
    digits = _hex_digits(mac)
    if len(digits) < 2:
        return False
    return bool(int(digits[:2], 16) & 0x02)


def is_multicast(mac: str) -> bool:
    digits = _hex_digits(mac)
    if len(digits) < 2:
        return False
    return bool(int(digits[:2], 16) & 0x01)


def lookup_vendor(mac: str) -> str | None:
    digits = _hex_digits(mac)
    if len(digits) < 6:
        return None
    return _oui_table().get(digits[:6])


def lookup(query: str) -> dict[str, object]:
    digits = _hex_digits(query)
    if len(digits) < 6:
        raise ValueError("Enter at least 6 hex digits (e.g. a0:85:e3 or a full MAC address)")
    if len(digits) > 12:
        raise ValueError("MAC address has too many hex digits")
    prefix = digits[:6]
    formatted_prefix = ":".join(prefix[i : i + 2] for i in range(0, 6, 2)).lower()
    formatted_mac = (
        ":".join(digits[i : i + 2] for i in range(0, 12, 2)).lower()
        if len(digits) == 12
        else None
    )
    laa = bool(int(prefix[:2], 16) & 0x02)
    mcast = bool(int(prefix[:2], 16) & 0x01)
    vendor = _oui_table().get(prefix)
    return {
        "query": query.strip(),
        "prefix": formatted_prefix,
        "mac": formatted_mac,
        "vendor": vendor,
        "locally_administered": laa,
        "multicast": mcast,
    }
