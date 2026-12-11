import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from pydantic import Field

from homenet_tools.models import ID, Kind, Observation, Record, digest, key, normalized_mac, record
from . import oui

PHYSICAL_KINDS = {"host", "device", "panel", "port", "jack"}

LOCAL_KINDS = {"location", "device", "panel", "port", "jack", "cable", "host", "network", "vlan", "egress"}


class Alternative(Record):
    dataset: str
    updated_at: str


class Entry(Record):
    dataset: str
    updated_at: str
    location_id: str | None = None
    placement: dict | None = None
    alternatives: list[Alternative] = Field(default_factory=list)


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def db_path():
    return Path(os.environ.get("HOMENET_DB", "data/homenet.sqlite3"))


def configure_database():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
    finally:
        db.close()


@contextmanager
def connect(write=False):
    db = sqlite3.connect(db_path(), timeout=10, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield db
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        else:
            if db.in_transaction:
                db.execute("COMMIT")
    finally:
        db.close()


def lease_expired(value):
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
            return 0 < float(value) < datetime.now(UTC).timestamp()
        if isinstance(value, str):
            expiry = datetime.fromisoformat(value)
            return expiry.replace(tzinfo=expiry.tzinfo or UTC) < datetime.now(UTC)
    except (OverflowError, ValueError):
        pass
    return False


def raw_record(row):
    return Record.model_validate_json(row["payload"])


def strip_imported_location(item):
    if item.kind in PHYSICAL_KINDS:
        item.data.pop("location", None)
        item.refs.pop("location", None)
    return item


PRIORITY_ORDER = """
    CASE WHEN dataset='local' AND kind IN ('location','panel','jack','cable') THEN 0
         WHEN dataset NOT IN ('local','wiki') AND dataset NOT LIKE 'snapshot:%' THEN 1
         WHEN dataset='local' THEN 2 WHEN dataset LIKE 'snapshot:%' THEN 3 ELSE 4 END,
    dataset
"""


def _merge_rows(rows, operational):
    grouped = {}
    for row in rows:
        item = strip_imported_location(raw_record(row))
        if item.kind == "lease" and lease_expired(item.data.get("expires")):
            continue
        item.data.update(operational.get((row["dataset"], item.id), {}))
        if item.id in grouped:
            effective = grouped[item.id]
            effective.alternatives.append(Alternative(**item.model_dump(), dataset=row["dataset"], updated_at=row["updated_at"]))
            if row["dataset"] in {"wiki", "local"}:
                for field in ("notes", "role", "label", "identified_macs", "scope", "retired"):
                    if field in item.data:
                        if row["dataset"] == "local" and field != "role":
                            effective.data[field] = item.data[field]
                        else:
                            effective.data.setdefault(field, item.data[field])
                if "vlan" in item.refs:
                    effective.refs.setdefault("vlan", item.refs["vlan"])
        else:
            grouped[item.id] = Entry(**item.model_dump(), dataset=row["dataset"], updated_at=row["updated_at"])
    return grouped


def entries(db):
    rows = db.execute(f"SELECT * FROM records ORDER BY {PRIORITY_ORDER}")
    operational = {(row["dataset"], row["id"]): json.loads(row["payload"])
                   for row in db.execute("SELECT * FROM measurements")}
    grouped = _merge_rows(rows, operational)
    for assignment in db.execute("SELECT record_id,location_id FROM physical_locations"):
        item = grouped.get(assignment["record_id"])
        location = grouped.get(assignment["location_id"])
        if item and item.kind in PHYSICAL_KINDS and location and location.kind == "location":
            item.location_id = location.id
            item.refs["location"] = location.id
    for row in db.execute("SELECT * FROM device_placements"):
        item = grouped.get(row["record_id"])
        if item and item.kind in PHYSICAL_KINDS:
            item.placement = {
                "record_id": row["record_id"],
                "level_id": row["level_id"],
                "x_m": row["x_m"],
                "y_m": row["y_m"],
                "z_m": row["z_m"],
                "mount": row["mount"],
                "location_path": row["location_path"],
                "location_segments": json.loads(row["location_segments"]),
                "updated_at": row["updated_at"],
            }
    return sorted(grouped.values(), key=lambda item: (item.kind, item.name.casefold(), item.id))


def entry(db, identifier):
    rows = db.execute(f"SELECT * FROM records WHERE id=? ORDER BY {PRIORITY_ORDER}", (identifier,)).fetchall()
    if not rows:
        return None
    operational = {(row["dataset"], row["id"]): json.loads(row["payload"])
                   for row in db.execute("SELECT * FROM measurements WHERE id=?", (identifier,))}
    item = _merge_rows(rows, operational).get(identifier)
    if item and item.kind in PHYSICAL_KINDS:
        assignment = db.execute("SELECT location_id FROM physical_locations WHERE record_id=?", (identifier,)).fetchone()
        if assignment:
            exists = db.execute("SELECT 1 FROM records WHERE id=? AND kind='location' LIMIT 1",
                                (assignment["location_id"],)).fetchone()
            if exists:
                item.location_id = assignment["location_id"]
                item.refs["location"] = assignment["location_id"]
        placed = db.execute("SELECT * FROM device_placements WHERE record_id=?", (identifier,)).fetchone()
        if placed:
            item.placement = {
                "record_id": placed["record_id"],
                "level_id": placed["level_id"],
                "x_m": placed["x_m"],
                "y_m": placed["y_m"],
                "z_m": placed["z_m"],
                "mount": placed["mount"],
                "location_path": placed["location_path"],
                "location_segments": json.loads(placed["location_segments"]),
                "updated_at": placed["updated_at"],
            }
    return item


def prune_expired_leases(db):
    expired = [
        (row["dataset"], row["id"])
        for row in db.execute("SELECT dataset,id,payload FROM records WHERE kind='lease'")
        if lease_expired(raw_record(row).data.get("expires"))
    ]
    if expired:
        db.executemany("DELETE FROM records WHERE dataset=? AND id=?", expired)
    return len(expired)


def prune_sightings(db, retention_days=None):
    days = int(os.environ.get("HOMENET_SIGHTING_RETENTION_DAYS", "90")) if retention_days is None else retention_days
    if days <= 0:
        return 0
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    cursor = db.execute("DELETE FROM sightings WHERE last_seen<?", (cutoff,))
    return cursor.rowcount


def insert(db, dataset, item, at):
    db.execute("""INSERT INTO records VALUES (?,?,?,?,?,?)
        ON CONFLICT(dataset,id) DO UPDATE SET kind=excluded.kind,name=excluded.name,
        payload=excluded.payload,updated_at=excluded.updated_at""",
        (dataset, item.id, item.kind, item.name, item.model_dump_json(), at))


def audit(db, actor, action, subject, before=None, after=None):
    db.execute("INSERT INTO audit(at,actor,action,subject,before,after) VALUES(?,?,?,?,?,?)",
               (now(), actor, action, subject, before, after))


def validate_records(items):
    indexed = {}
    for item in items:
        if not item.id.startswith(item.kind + ":") or any(not re.fullmatch(ID, ref) for ref in item.refs.values()):
            raise ValueError(f"Invalid ID or reference for {item.id}")
        for field in ("macs", "identified_macs"):
            if field in item.data:
                values = item.data[field]
                if not isinstance(values, list) or any(not normalized_mac(mac) for mac in values):
                    raise ValueError(f"Invalid {field} for {item.id}")
                item.data[field] = sorted({normalized_mac(mac) for mac in values})
        if "scope" in item.data and not isinstance(item.data["scope"], str):
            raise ValueError(f"Invalid observation scope for {item.id}")
        if item.id in indexed and indexed[item.id] != item:
            raise ValueError(f"Conflicting records for {item.id}")
        indexed[item.id] = item
    return list(indexed.values())


def import_records(db, dataset, items, actor, *, collected_at=None, coverage=None):
    items = validate_records([strip_imported_location(item.model_copy(deep=True)) for item in items])
    payload = json.dumps([item.model_dump() for item in sorted(items, key=lambda row: row.id)],
                         sort_keys=True)
    identity = digest(json.dumps([dataset, payload, collected_at, coverage]))
    if db.execute("SELECT 1 FROM imports WHERE dataset=? AND id=?", (dataset, identity,)).fetchone():
        return False
    at = now()
    # Promote the physical records once. Later wiki imports can refresh reference
    # material without replacing locally edited or removed cabling.
    if dataset == "wiki":
        first_seed = not db.execute("SELECT 1 FROM imports WHERE dataset='wiki'").fetchone()
        if first_seed:
            for item in items:
                if item.kind in {"location", "panel", "jack", "cable"} or "panel" in item.refs:
                    exists = db.execute("SELECT 1 FROM records WHERE dataset='local' AND id=?", (item.id,)).fetchone()
                    if not exists:
                        item = item.model_copy(update={"data": {**item.data, "provenance": "Homelab wiki"}})
                        insert(db, "local", item, at)
                        audit(db, actor, "seed", item.id, after=item.model_dump_json())
        items = [item for item in items if item.kind not in {"location", "panel", "jack", "cable"}
                 and "panel" not in item.refs]
    old = {row["id"]: row["payload"] for row in db.execute(
        "SELECT id,payload FROM records WHERE dataset=?", (dataset,))}
    db.execute("DELETE FROM records WHERE dataset=?", (dataset,))
    for item in items:
        insert(db, dataset, item, at)
        before = old.pop(item.id, None)
        after = item.model_dump_json()
        if before != after:
            audit(db, actor, "import", item.id, before, after)
    for identifier, before in old.items():
        audit(db, actor, "import-remove", identifier, before)

    db.execute("INSERT OR REPLACE INTO imports VALUES (?,?,?)", (dataset, identity, at))
    db.execute("""INSERT INTO sources(id,status,attempted_at,collected_at,coverage,origin)
        VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,
        attempted_at=excluded.attempted_at,collected_at=excluded.collected_at,coverage=excluded.coverage""",
        (dataset, "snapshot", at, collected_at, coverage, "wiki" if dataset == "wiki" else "import"))
    return True


def save_observations(db, observations, dataset, at):
    for observation in observations:
        if not (mac := normalized_mac(observation.mac)):
            continue
        payload = observation.model_dump()
        payload.update(mac=mac, dataset=dataset)
        observation_id = digest(json.dumps(payload, sort_keys=True))
        db.execute("""INSERT INTO sightings VALUES (?,?,?,?,?,?) ON CONFLICT(id)
            DO UPDATE SET last_seen=excluded.last_seen""",
            (observation_id, observation.scope, mac, at, at, json.dumps(payload)))


def host_sightings(db, rows):
    identities = {}
    explicit = {}
    controller_ids = {}
    for entry in rows:
        if controller_id := entry.data.get("controller_id"):
            controller_ids[f"device:unifi/{controller_id}"] = entry.id
        if entry.kind not in {"host", "device", "reservation"}:
            continue
        scope = entry.data.get("scope", "homelab")
        for mac in entry.data.get("identified_macs", []):
            explicit.setdefault((scope, mac), set()).add(entry.id)
        for mac in entry.data.get("macs", []):
            if normalized := normalized_mac(mac):
                owner = entry.refs.get("host", entry.id)
                identities.setdefault((entry.data.get("scope", "homelab"), normalized), set()).add(owner)
    groups = {}
    sources = {row["id"]: row for row in db.execute("SELECT id,interval_seconds,collected_at FROM sources")}
    nightly = {"hasivo:hasivo-cave:fdb", "hasivo:hasivo-dc:fdb", "horaco:fdb"}
    nightly_window = int(os.environ.get("HOMENET_NIGHTLY_INTERVAL", "86400")) + 3600
    current = datetime.now(UTC)
    for row in db.execute("SELECT * FROM sightings ORDER BY last_seen DESC, id"):
        k = row["scope"], row["mac"]
        evidence = {**json.loads(row["payload"]), "first_seen": row["first_seen"],
                    "last_seen": row["last_seen"]}
        group = groups.setdefault(k, {"id": digest(":".join(k)), "scope": k[0], "mac": k[1],
                                     "vendor": oui.lookup_vendor(k[1]),
                                     "locally_administered": oui.is_locally_administered(k[1]),
                                     "last_seen": row["last_seen"], "evidence": []})
        evidence["attachment"] = controller_ids.get(evidence["attachment"], evidence["attachment"])
        dataset = evidence["dataset"]
        source = sources.get(dataset)
        interval = source["interval_seconds"] if source else None
        seconds = nightly_window if dataset in nightly else (interval or 60) * 3
        seen = datetime.fromisoformat(evidence["last_seen"])
        published = source["collected_at"] if source else None
        in_latest_snapshot = (evidence["method"] not in {"fdb", "wifi"} or not published
                              or seen >= datetime.fromisoformat(published))
        evidence["active"] = in_latest_snapshot and current - seen <= timedelta(seconds=seconds)
        group["evidence"].append(evidence)
    for k, group in groups.items():
        matches = sorted(identities.get(k, ()))
        if k in explicit:
            matches = sorted(explicit[k])
        group["host_id"] = matches[0] if len(matches) == 1 else None
        group["candidates"] = matches
    return list(groups.values())
