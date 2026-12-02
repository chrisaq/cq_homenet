import json
import os
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from homenet_tools.models import Capture, Observation

from . import store

OWNERS = {
    "opnsense:interfaces": {"device", "interface", "port", "network"},
    "opnsense:egress": {"egress"},
    "opnsense:vlans": {"vlan"},
    "opnsense:pools": {"pool"},
    "opnsense:hosts": {"dns", "host", "reservation"},
    "opnsense:rules": {"rule"}, "opnsense:aliases": {"alias"},
    "opnsense:arp": set(), "opnsense:ndp": set(), "opnsense:leases": {"lease"},
    "unifi:devices": {"device"}, "unifi:ssids": {"ssid"}, "unifi:clients": set(),
    "edgeswitch:ports": {"device", "port"}, "edgeswitch:neighbors": {"neighbor"},
    "edgeswitch:fdb": set(), "snapshot:opnsense-firewall": {"rule", "alias"},
    "hasivo:ports": {"device", "port"}, "hasivo:fdb": set(),
    "horaco:ports": {"device", "port"}, "horaco:fdb": set(),
}

OBSERVERS = {
    "opnsense:arp": "arp", "opnsense:ndp": "ndp", "opnsense:leases": "lease",
    "unifi:clients": "wifi", "edgeswitch:fdb": "fdb", "hasivo:fdb": "fdb", "horaco:fdb": "fdb",
}
MEASUREMENTS = {"status", "speed_mbps"}
NIGHTLY_PREFIXES = ("hasivo:", "horaco:")
TABLE_KEYS = {"records": ("dataset", "id"), "sources": ("id",),
              "sightings": ("id",), "measurements": ("dataset", "id"),
              "physical_locations": ("record_id",)}


class Conflict(ValueError):
    pass


class Layer(store.Record):
    dataset: str = Field(min_length=1, max_length=140)
    updated_at: datetime


class SourceLayer(BaseModel):
    id: str
    status: str
    attempted_at: datetime | None = None
    collected_at: datetime | None = None
    detail: str | None = None
    interval_seconds: int | None = None
    coverage: str | None = None
    origin: str


class SightingLayer(Observation):
    dataset: str
    first_seen: datetime
    last_seen: datetime


class Measurement(BaseModel):
    dataset: str
    id: str
    data: dict[str, str | int | float | bool | None]


class Bundle(BaseModel):
    format: Literal["homenet.inventory"] = "homenet.inventory"
    version: Literal[1] = 1
    scope: Literal["full", "selection"] = "full"
    records: list[Layer] = Field(max_length=50000)
    sources: list[SourceLayer] = Field(default_factory=list, max_length=5000)
    sightings: list[SightingLayer] = Field(default_factory=list, max_length=50000)
    measurements: list[Measurement] = Field(default_factory=list, max_length=50000)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def stamp(value):
    if value.utcoffset() is None:
        raise ValueError("Timestamps must include a timezone")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def rows(db, table):
    return {tuple(row[key] for key in TABLE_KEYS[table]): dict(row)
            for row in db.execute(f"SELECT * FROM {table}")}


def get(db, table, key):
    condition = " AND ".join(column + "=?" for column in TABLE_KEYS[table])
    row = db.execute(f"SELECT * FROM {table} WHERE {condition}", key).fetchone()
    return dict(row) if row else None


def put(db, table, key, value):
    predicate = " AND ".join(column + "=?" for column in TABLE_KEYS[table])
    if value is None:
        db.execute(f"DELETE FROM {table} WHERE {predicate}", key)
        return
    columns = ",".join(value)
    placeholders = ",".join("?" for _ in value)
    db.execute(f"INSERT OR REPLACE INTO {table} ({columns}) VALUES ({placeholders})", list(value.values()))


def record_row(dataset, item, at):
    return dict(dataset=dataset, id=item.id, kind=item.kind, name=item.name,
                payload=encode(item.model_dump()), updated_at=at)


def owner(source):
    kind, *parts = source.split(":")
    if len(parts) == 2 and kind == "hasivo" and parts[0] in {"hasivo-dc", "hasivo-cave"}:
        return f"{kind}:{parts[-1]}"
    return source


def validate_scope(source, records, observations, *, bind=True):
    dataset = owner(source)
    kinds = OWNERS.get(dataset)
    if kinds is None:
        raise ValueError("Unknown capture source")
    for item in records:
        if item.kind not in kinds or "identified_macs" in item.data:
            raise ValueError(f"{source} cannot publish {item.kind} or manual identity")
        if bind and dataset in {"hasivo:ports", "edgeswitch:ports", "opnsense:interfaces", "horaco:ports"}:
            if dataset == "hasivo:ports":
                device = source.split(":")[1]
            elif dataset == "horaco:ports":
                device = "horaco"
            elif dataset == "edgeswitch:ports":
                device = store.key(os.environ.get("HOMENET_SWITCH_NAME", "edgeswitch1"))
            else:
                device = store.key(os.environ.get("HOMENET_ROUTER_NAME", "routelord"))
            if item.kind == "device" and item.id != f"device:{device}":
                raise ValueError("Device belongs to a different source")
            if item.kind in {"port", "interface"} and not item.id.startswith(f"{item.kind}:{device}/"):
                raise ValueError("Port belongs to a different source")
    if any(OBSERVERS.get(dataset) != item.method or item.scope != "homelab"
           or not store.normalized_mac(item.mac) for item in observations):
        raise ValueError("Observation is invalid for this source")


def add_proposal(db, source, kind, body, actor, fingerprint, undo_of=None):
    identifier = uuid4().hex
    db.execute("""INSERT INTO proposals
        (id,source,kind,status,actor,created_at,fingerprint,body,undo_of)
        VALUES (?,?,?,'pending',?,?,?,?,?)""",
        (identifier, source, kind, actor, store.now(), fingerprint, encode(body), undo_of))
    return identifier


def update_health(db, capture, interval, published_at=None):
    status = {"complete": "ok", "partial": "partial", "failed": "error",
              "unsupported": "unsupported"}[capture.status]
    origin = "import" if capture.source.startswith("snapshot:") else "collector"
    db.execute("""INSERT INTO sources VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET status=excluded.status,attempted_at=excluded.attempted_at,
        collected_at=COALESCE(excluded.collected_at,sources.collected_at),detail=excluded.detail,
        interval_seconds=COALESCE(excluded.interval_seconds,sources.interval_seconds),
        coverage=excluded.coverage""",
        (capture.source, status, store.now(), published_at, capture.detail, interval, capture.coverage, origin))


def reconcile(db, source, records):
    if source == "unifi:devices":
        previous = {item.data.get("controller_id"): item.id for row in
                    db.execute("SELECT * FROM records WHERE dataset=?", (source,))
                    if (item := store.raw_record(row)).data.get("controller_id")}
        known = {}
        for row in db.execute("SELECT * FROM records WHERE kind='device' AND dataset IN ('wiki','local')"):
            item = store.raw_record(row)
            for mac in item.data.get("macs", []):
                known.setdefault(mac, set()).add(item.id)
        output = []
        for item in records:
            controller_id = item.data.get("controller_id")
            matches = {identifier for mac in item.data.get("macs", []) for identifier in known.get(mac, ())}
            canonical = previous.get(controller_id)
            if not canonical and len(matches) == 1:
                canonical = next(iter(matches))
            if not canonical and isinstance(controller_id, str):
                canonical = "device:unifi/" + store.key(controller_id)
            output.append(item.model_copy(update={"id": canonical or item.id}))
        return output
    if source == "opnsense:hosts":
        devices = {row["id"] for row in db.execute("SELECT DISTINCT id FROM records WHERE kind='device'")}
        result = []
        for item in records:
            host = item.id if item.kind == "host" else item.refs.get("host", "")
            device = "device:" + host.partition(":")[2]
            if host.startswith("host:") and device in devices:
                if item.kind == "host":
                    continue
                item = item.model_copy(update={"refs": {**item.refs, "host": device}})
            result.append(item)
        return result
    return records


def stage_capture(db, capture, actor, interval=None):
    candidates = [store.strip_imported_location(item.model_copy(deep=True)) for item in capture.records]
    records = sorted(store.validate_records(reconcile(db, capture.source, candidates)), key=lambda item: item.id)
    validate_scope(capture.source, records, capture.observations)
    source = capture.source
    if interval is None and source.startswith(NIGHTLY_PREFIXES):
        interval = int(os.environ.get("HOMENET_NIGHTLY_INTERVAL", "86400"))
    at = stamp(capture.captured_at)
    if capture.captured_at > datetime.now(UTC) + timedelta(minutes=5):
        raise ValueError("Capture time is in the future")
    prior = db.execute("SELECT * FROM capture_watermarks WHERE source=?", (source,)).fetchone()
    current = db.execute("SELECT * FROM sources WHERE id=?", (source,)).fetchone()
    latest = max((value for value in (
        prior["captured_at"] if prior else None,
        stamp(datetime.fromisoformat(current["collected_at"])) if current and current["collected_at"] else None,
    ) if value), default="")
    content = capture.model_dump(mode="json", exclude={"captured_at", "records", "observations"})
    content["records"] = [item.model_dump(mode="json") for item in records]
    content["observations"] = sorted([item.model_dump(mode="json") for item in capture.observations], key=encode)
    fingerprint = store.digest(encode(content))
    stale = at < latest or (prior and at == prior["captured_at"] and fingerprint != prior["fingerprint"])
    db.execute("INSERT INTO capture_runs(source,captured_at,received_at,status,detail,coverage) VALUES(?,?,?,?,?,?)",
               (source, at, store.now(), "older" if stale else capture.status, capture.detail, capture.coverage))
    cutoff = (datetime.now(UTC) - timedelta(days=90)).isoformat(timespec="seconds")
    db.execute("DELETE FROM capture_runs WHERE received_at<?", (cutoff,))
    db.execute("DELETE FROM proposals WHERE kind='capture' AND status='superseded' AND resolved_at<?", (cutoff,))
    store.prune_sightings(db)
    if stale:
        return None
    if capture.status != "complete":
        update_health(db, capture, interval)
        return None
    db.execute("INSERT OR REPLACE INTO capture_watermarks VALUES (?,?,?)", (source, at, fingerprint))
    store.save_observations(db, capture.observations, source, at)
    dataset = owner(source)
    if dataset == "opnsense:leases":
        # Leases are transient. A successful list refreshes their reported expiry,
        # while disappearance from a response never deletes a still-valid lease.
        for item in records:
            if item.data.get("expires") is not None:
                store.insert(db, source, item, at)
        store.prune_expired_leases(db)
        update_health(db, capture, interval, at)
        return None

    if dataset in OBSERVERS:
        update_health(db, capture, interval, at)
        return None
    active = {row["id"]: store.raw_record(row) for row in
              db.execute("SELECT * FROM records WHERE dataset=?", (source,))}
    for item in records:
        if item.kind in {"device", "port", "interface"}:
            values = {key: item.data.pop(key) for key in MEASUREMENTS if key in item.data}
            values = {key: value for key, value in values.items()
                      if value is None or isinstance(value, (str, int, float, bool))}
            if values:
                put(db, "measurements", (source, item.id),
                    {"dataset": source, "id": item.id, "payload": encode(values)})
    for item in active.values():
        if item.kind in {"device", "port", "interface"}:
            for key in MEASUREMENTS:
                item.data.pop(key, None)
    incoming = {item.id: item for item in records}
    if incoming == active and (incoming or current and current["collected_at"]):
        db.execute("UPDATE proposals SET status='superseded',resolved_at=? WHERE source=? AND status='pending' AND kind='capture'",
                   (store.now(), source))
        update_health(db, capture, interval, at)
        return None

    update_health(db, capture, interval)
    body = capture.model_dump(mode="json", exclude={"observations"})
    body["captured_at"] = at
    body["records"] = [item.model_dump(mode="json") for item in records]
    signature = store.digest(encode({key: body[key] for key in ("source", "records")}))
    existing = db.execute("""SELECT id,status,fingerprint FROM proposals WHERE source=? AND kind='capture'
        ORDER BY rowid DESC LIMIT 1""", (source,)).fetchone()
    same = existing and existing["fingerprint"] == signature
    if same and existing["status"] == "pending":
        return existing["id"]
    db.execute("UPDATE proposals SET status='superseded',resolved_at=? WHERE source=? AND status='pending' AND kind='capture'",
               (store.now(), source))
    if same and existing["status"] == "dismissed":
        return None
    return add_proposal(db, source, "capture", body, actor, signature)


def export(db, selected=None):
    record_rows = {
        key: row for key, row in rows(db, "records").items()
        if not (row["kind"] == "lease" and store.lease_expired(store.raw_record(row).data.get("expires")))
    }
    if selected is not None:
        all_ids = {key[1] for key in record_rows}
        if missing := set(selected) - all_ids:
            raise ValueError("Unknown selection: " + ", ".join(sorted(missing)))
        included = set(selected)
        entries = [store.raw_record(row) for row in record_rows.values()]
        by_location = {}
        for row in db.execute("SELECT record_id,location_id FROM physical_locations"):
            if row["record_id"] in all_ids:
                by_location.setdefault(row["location_id"], set()).add(row["record_id"])
        while True:
            owned = {item.id for item in entries
                     if any(item.refs.get(parent) in included for parent in ("panel", "device", "location"))}
            for loc_id in included & by_location.keys():
                owned.update(by_location[loc_id])
            if owned <= included:
                break
            included.update(owned)
        included.update(item.id for item in entries if item.kind == "cable"
                        and included.intersection(item.refs.values()))
        while True:
            refs = {ref for row in record_rows.values() if row["id"] in included
                    for ref in store.raw_record(row).refs.values()}
            next_ids = included | (refs & all_ids)
            if next_ids == included:
                break
            included = next_ids
        record_rows = {key: value for key, value in record_rows.items() if key[1] in included}
    datasets = {key[0] for key in record_rows}
    return Bundle(
        scope="full" if selected is None else "selection",
        records=[Layer(**store.strip_imported_location(store.raw_record(row)).model_dump(), dataset=row["dataset"], updated_at=row["updated_at"])
                 for _, row in sorted(record_rows.items())],
        sources=[SourceLayer(**row) for _, row in sorted(rows(db, "sources").items())
                 if (row["collected_at"] or row["origin"] == "wiki") and (selected is None or row["id"] in datasets)],
        sightings=[SightingLayer(**json.loads(row["payload"]), first_seen=row["first_seen"], last_seen=row["last_seen"])
                   for _, row in sorted(rows(db, "sightings").items())] if selected is None else [],
        measurements=[Measurement(dataset=row["dataset"], id=row["id"], data=json.loads(row["payload"]))
                      for key, row in sorted(rows(db, "measurements").items()) if key in record_rows],
    )


def bundle_rows(bundle):
    for layer in bundle.records:
        item = store.validate_records([store.strip_imported_location(store.Record(**layer.model_dump()))])[0]
        if layer.dataset not in {"wiki", "local"}:
            validate_scope(layer.dataset, [item], [], bind=False)
        yield "records", record_row(layer.dataset, item, stamp(layer.updated_at))
    for source in bundle.sources:
        value = source.model_dump()
        if bundle.scope == "selection":
            value.update(status="snapshot", coverage="Partial inventory bundle", interval_seconds=None, detail=None)
        for field in ("attempted_at", "collected_at"):
            if value[field]:
                value[field] = stamp(value[field])
        yield "sources", value
    for item in bundle.sightings:
        payload = item.model_dump(exclude={"first_seen", "last_seen"})
        mac = store.normalized_mac(item.mac)
        if not mac or item.first_seen > item.last_seen:
            raise ValueError("Invalid observation in bundle")
        payload["mac"] = mac
        yield "sightings", dict(id=store.digest(json.dumps(payload, sort_keys=True)), scope=item.scope,
                                 mac=mac, first_seen=stamp(item.first_seen), last_seen=stamp(item.last_seen),
                                 payload=encode(payload))
    for item in bundle.measurements:
        if set(item.data) - MEASUREMENTS:
            raise ValueError("Invalid operational measurement")
        yield "measurements", dict(dataset=item.dataset, id=item.id, payload=encode(item.data))


def stage_bundle(db, bundle, actor):
    keys = set()
    for table, row in bundle_rows(bundle):
        key = (table, *(row[column] for column in TABLE_KEYS[table]))
        if key in keys:
            raise ValueError("Duplicate row in bundle")
        keys.add(key)
    body = bundle.model_dump(mode="json")
    fingerprint = store.digest(encode(body))
    existing = db.execute("SELECT id FROM proposals WHERE kind='bundle' AND fingerprint=? AND status IN ('pending','applied')",
                          (fingerprint,)).fetchone()
    return existing["id"] if existing else add_proposal(db, "inventory", "bundle", body, actor, fingerprint)


def proposal(db, identifier):
    row = db.execute("SELECT * FROM proposals WHERE id=?", (identifier,)).fetchone()
    if not row:
        raise LookupError("Import proposal not found")
    return dict(row)


def listing(db):
    return [dict(row) for row in db.execute("""SELECT id,source,kind,status,actor,created_at,resolved_at,
        resolved_by,undo_of,(journal IS NOT NULL) AS has_journal,
        (journal IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM proposals inverse WHERE inverse.undo_of=proposals.id
            AND inverse.status IN ('pending','applied'))) AS can_undo FROM proposals ORDER BY (status='pending') DESC,created_at DESC,id LIMIT 300""")]


def fork_change(table, key, before, after):
    return dict(table=table, key=list(key), before=before, after=after)


def plan(db, identifiers):
    changes = {}
    conflicts = []
    replaceable_conflicts = []
    kinds = {proposal(db, identifier)["kind"] for identifier in identifiers}
    if len(identifiers) > 1 and kinds != {"capture"}:
        raise Conflict("Review bundle and undo proposals individually")
    for identifier in identifiers:
        row = proposal(db, identifier)
        if row["status"] != "pending":
            raise Conflict("Import proposal is no longer pending")
        body = json.loads(row["body"])
        if row["kind"] == "undo":
            for change in body["changes"]:
                table, key = change["table"], tuple(change["key"])
                if get(db, table, key) != change["before"]:
                    conflicts.append(f"Later changes overlap {key[-1]}")
                changes[(table, key)] = change
            continue
        if row["kind"] == "capture":
            source = row["source"]
            capture = Capture.model_validate(body)
            incoming = {item.id for item in capture.records}
            before = {r["id"]: dict(r) for r in db.execute("SELECT * FROM records WHERE dataset=?", (source,))}
            for old in before.keys() - incoming:
                changes[("records", (source, old))] = fork_change("records", (source, old), before[old], None)
            proposed = (("records", record_row(source, store.strip_imported_location(item), body["captured_at"])) for item in capture.records)
        else:
            proposed = bundle_rows(Bundle.model_validate(body))
        for table, after in proposed:
            key = tuple(after[column] for column in TABLE_KEYS[table])
            before = get(db, table, key)
            if table == "records" and row["kind"] == "capture" and not row["source"].startswith("snapshot:"):
                peer = db.execute("""SELECT dataset FROM records WHERE id=? AND dataset<>? AND
                    dataset NOT IN ('wiki','local') AND dataset NOT LIKE 'snapshot:%' LIMIT 1""",
                    (after["id"], row["source"])).fetchone()
                if peer:
                    conflicts.append(f"Ownership conflict for {after['id']}: {peer['dataset']} and {row['source']}")
            if before and table == "records" and store.raw_record(before) == store.raw_record(after):
                continue
            if before == after:
                continue
            if row["kind"] == "bundle" and before:
                replaceable_conflicts.append(f"Existing {table} differs for {' / '.join(key)}")
            change = fork_change(table, key, before, after)
            if (table, key) in changes and changes[(table, key)] != change:
                conflicts.append(f"Proposals disagree on {' / '.join(key)}")
            changes[(table, key)] = change
    ordered = [changes[key] for key in sorted(changes)]
    owners = {}
    for change in ordered:
        if change["table"] != "records" or not change["after"]:
            continue
        dataset, record_id = change["key"]
        if dataset not in {"local", "wiki"} and not dataset.startswith("snapshot:"):
            if record_id in owners and owners[record_id] != dataset:
                conflicts.append(f"Ownership conflict for {record_id}")
            owners[record_id] = dataset
    conflicts = sorted(set(conflicts))
    replaceable_conflicts = sorted(set(replaceable_conflicts))
    additions = [change for change in ordered if change["after"] is not None]
    missing = validate_references(db, additions)
    removal_warnings = {}
    for change in ordered:
        if change["after"] is None and change["table"] == "records":
            if broken := validate_references(db, [*additions, change]):
                extra = sorted(set(broken) - set(missing))
                if extra:
                    removal_warnings[encode([change["table"], change["key"]])] = extra
    return {"changes": ordered, "conflicts": conflicts, "replaceable_conflicts": replaceable_conflicts,
            "missing_references": missing, "removal_warnings": removal_warnings,
            "revision": store.digest(encode([sorted(identifiers), ordered, conflicts, replaceable_conflicts, missing, removal_warnings]))}


def validate_references(db, changes):
    before = rows(db, "records")
    after = before.copy()
    for change in changes:
        if change["table"] != "records":
            continue
        key = tuple(change["key"])
        if change["after"] is None:
            after.pop(key, None)
        else:
            after[key] = change["after"]

    def unresolved(records):
        ids = {key[1] for key in records}
        missing = {(row["id"], ref) for row in records.values()
                   for ref in store.strip_imported_location(store.raw_record(row)).refs.values() if ref not in ids}
        return missing | {(row["record_id"], row["location_id"]) for row in db.execute(
            "SELECT record_id,location_id FROM physical_locations")
            if row["record_id"] in ids and row["location_id"] not in ids}

    return sorted((unresolved(after) | cable_conflicts(after))
                  - (unresolved(before) | cable_conflicts(before)))


def cable_conflicts(records):
    items = {row["id"]: store.raw_record(row) for row in records.values()}
    occupied = {}
    issues = set()
    for item in items.values():
        if item.kind != "cable":
            continue
        ends = (item.refs.get("a"), item.refs.get("b"))
        for endpoint in ends:
            if endpoint not in items or items[endpoint].kind not in {"port", "jack"}:
                issues.add((item.id, endpoint or "physical endpoint"))
        if ends[0] == ends[1]:
            issues.add((item.id, "two distinct endpoints"))
        if item.data.get("status") == "planned" or item.data.get("retired"):
            continue
        for endpoint in ends:
            if endpoint in occupied:
                first, second = sorted((item.id, occupied[endpoint]))
                issues.add((first, f"{endpoint} is already occupied by {second}"))
            occupied[endpoint] = item.id
    return issues


def approve(db, identifiers, revision, removals, replacements, actor):
    preview = plan(db, identifiers)
    if preview["revision"] != revision:
        raise Conflict("Inventory changed. Review the updated diff before approving.")
    if preview["conflicts"]:
        raise Conflict("; ".join(preview["conflicts"]))
    is_undo = any(proposal(db, identifier)["kind"] == "undo" for identifier in identifiers)
    is_bundle = any(proposal(db, identifier)["kind"] == "bundle" for identifier in identifiers)
    changes = []
    for change in preview["changes"]:
        change_id = encode([change["table"], change["key"]])
        if change["after"] is None and change_id not in removals:
            if is_undo:
                raise Conflict("Select all reversal removals to approve undo")
            continue
        if is_bundle and change["before"] is not None and change_id not in replacements:
            continue
        changes.append(change)
    if missing := validate_references(db, changes):
        raise Conflict("Unresolved references: " + ", ".join(f"{item} → {target}" for item, target in missing))
    at = store.now()
    for change in changes:
        put(db, change["table"], tuple(change["key"]), change["after"])
    # Clean up orphaned physical_locations when all layers of a record were removed.
    removed_ids = {change["key"][1] for change in changes if change["table"] == "records" and change["after"] is None}
    for record_id in sorted(removed_ids):
        if not db.execute("SELECT 1 FROM records WHERE id=? LIMIT 1", (record_id,)).fetchone():
            loc_row = get(db, "physical_locations", (record_id,))
            if loc_row is not None:
                put(db, "physical_locations", (record_id,), None)
                changes.append(fork_change("physical_locations", (record_id,), loc_row, None))
    publications = {}
    # Store the shared journal once since a grouped approval is one transaction.
    lead = identifiers[0]
    for identifier in identifiers:
        row = proposal(db, identifier)
        body = json.loads(row["body"])
        publication = {}
        if row["kind"] == "capture":
            publication = {row["source"]: body["captured_at"]}
        elif row["kind"] == "undo":
            publication = body["publications"]
        for source, published_at in publication.items():
            current = get(db, "sources", (source,))
            if current:
                publications[source] = current["collected_at"]
                db.execute("UPDATE sources SET collected_at=? WHERE id=?", (published_at, source))
        db.execute("UPDATE proposals SET status='applied',resolved_at=?,resolved_by=? WHERE id=?",
                   (at, actor, identifier))
    journal = encode({"changes": changes, "publications": publications})
    db.execute("UPDATE proposals SET journal=? WHERE id=?", (journal, lead))
    store.audit(db, actor, "approve-import", lead, after=journal)
    return lead


def undo(db, identifier, actor):
    row = proposal(db, identifier)
    if row["status"] != "applied" or not row["journal"]:
        raise Conflict("There is no applied journal for this proposal group")
    existing = db.execute("SELECT id FROM proposals WHERE undo_of=? AND status IN ('pending','applied')",
                          (identifier,)).fetchone()
    if existing:
        return existing["id"]
    journal = json.loads(row["journal"])
    inverse = [fork_change(change["table"], change["key"], change["after"], change["before"])
               for change in journal["changes"]]
    body = {"changes": inverse, "publications": journal["publications"]}
    return add_proposal(db, row["source"], "undo", body, actor, store.digest(row["journal"]), identifier)


def dismiss(db, identifier, actor):
    if proposal(db, identifier)["status"] != "pending":
        raise Conflict("Import proposal is no longer pending")
    db.execute("UPDATE proposals SET status='dismissed',resolved_at=?,resolved_by=? WHERE id=?",
               (store.now(), actor, identifier))
