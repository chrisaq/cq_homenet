from datetime import UTC, datetime
import hashlib
import re
from typing import Literal

from pydantic import BaseModel, Field, JsonValue, field_validator


Kind = Literal[
    "location", "device", "panel", "port", "jack", "cable", "interface",
    "vlan", "network", "ssid", "pool", "reservation", "lease", "dns",
    "rule", "alias", "attachment", "neighbor", "host", "egress",
]

ID = r"^[a-z][a-z0-9_-]*:[a-z0-9][a-z0-9._:/-]{0,190}$"


class Record(BaseModel):
    id: str = Field(pattern=ID)
    kind: Kind
    name: str = Field(min_length=1, max_length=250)
    refs: dict[str, str] = Field(default_factory=dict)
    data: dict[str, JsonValue] = Field(default_factory=dict)


class Observation(BaseModel):
    scope: str = "homelab"
    mac: str
    ip: str | None = None
    name: str | None = None
    attachment: str | None = None
    method: Literal["arp", "ndp", "lease", "wifi", "fdb"]
    vlan: int | None = None


def key(value):
    raw = str(value)
    slug = re.sub(r"[^a-z0-9._:/-]+", "-", raw.lower())
    slug = re.sub(r"^[^a-z0-9]+", "", slug).rstrip("-")
    if not slug:
        return "unknown"
    if len(slug) > 191:
        slug = f"{slug[:182].rstrip('-')}-{digest(raw)[:8]}"
    return slug


def normalized_mac(value):
    mac = re.sub(r"[:.\-]", "", str(value)).lower()
    if not re.fullmatch("[0-9a-f]{12}", mac) or int(mac[:2], 16) & 1 or not int(mac, 16):
        return None
    return ":".join(mac[i:i+2] for i in range(0, 12, 2))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def record(kind, name, identifier=None, *, refs=None, **data):
    label = (str(name).strip() if name is not None else "") or str(identifier or kind)
    if len(label) > 250:
        label = label[:249] + "…"
    return Record(id=f"{kind}:{key(identifier or label)}", kind=kind, name=label,
                  refs=refs or {}, data=data)


class Capture(BaseModel):
    format: Literal["homenet.capture"] = "homenet.capture"
    version: Literal[1] = 1
    source: str = Field(pattern=r"^[a-z][a-z0-9.-]*:[a-z0-9.-]+(?::[a-z0-9.-]+)?$", max_length=140)
    captured_at: datetime
    status: Literal["complete", "partial", "failed", "unsupported"] = "complete"
    coverage: str | None = Field(default=None, max_length=1000)
    detail: str | None = Field(default=None, max_length=300)
    records: list[Record] = Field(default_factory=list, max_length=50000)
    observations: list[Observation] = Field(default_factory=list, max_length=50000)

    @field_validator("captured_at")
    @classmethod
    def aware(cls, value):
        if value.utcoffset() is None:
            raise ValueError("Capture time must include a timezone")
        return value.astimezone(UTC)
