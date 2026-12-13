"""Shared metric digital floor plan (siteplan.v1) validation and SQLite storage."""
import json
import math
import os
import re
import threading
import time
import unicodedata
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from . import store

PLAN_ID = "default"
Point2D = tuple[float, float]
SYNC_TTL_SECONDS = 30.0
ATTR_KEY_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def normalize_attrs(attrs: dict[str, str] | None) -> dict[str, str]:
    if not attrs:
        return {}
    out: dict[str, str] = {}
    for raw_k, raw_v in attrs.items():
        if not isinstance(raw_k, str) or not isinstance(raw_v, str):
            raise ValueError("Placement attributes must be string key/value pairs")
        k = raw_k.strip()
        v = raw_v.strip()
        if not v:
            continue
        if not ATTR_KEY_RE.match(k):
            raise ValueError(f"Invalid placement attribute key {raw_k!r}")
        if len(v.encode("utf-8")) > 128 or any(unicodedata.category(ch).startswith("C") for ch in v):
            raise ValueError(f"Invalid placement attribute value for {k!r}")
        out[k] = v
    if len(out) > 32:
        raise ValueError("At most 32 placement attributes are supported")
    return out

_sync_lock = threading.Lock()
_sync_state: dict[str, object] = {
    "url": "",
    "etag": None,
    "plan_id": None,
    "revision": None,
    "last_check": 0.0,
}


def reset_sync_cache() -> None:
    with _sync_lock:
        _sync_state.update({"url": "", "etag": None, "plan_id": None, "revision": None, "last_check": 0.0})


def upstream_url() -> str:
    raw = os.environ.get("HOMENET_SITEPLAN_URL", "").strip().rstrip("/")
    if not raw:
        return ""
    if "/api/v1/" in raw:
        return raw
    return f"{raw}/api/v1/plan"


def upstream_configured() -> bool:
    return bool(upstream_url())


def editor_url(plan_id: str | None = None) -> str | None:
    public = os.environ.get("HOMENET_SITEPLAN_PUBLIC_URL", "").strip().rstrip("/")
    if not public:
        return None
    if plan_id:
        return f"{public}/?plan={quote(plan_id)}"
    return public


def validate_segment(segment: str) -> str:
    if not isinstance(segment, str):
        raise ValueError("Location segment must be a string")
    if (
        not segment
        or len(segment.encode("utf-8")) > 128
        or segment.strip() != segment
        or "." in segment
        or segment in {"*", "**"}
        or any(unicodedata.category(ch).startswith("C") for ch in segment)
    ):
        raise ValueError(f"Invalid location segment {segment!r}")
    return segment


def validate_segments(segments: list[str], *, allow_empty: bool = False) -> list[str]:
    if not allow_empty and not segments:
        raise ValueError("Location must have at least one segment")
    if len(segments) > 32:
        raise ValueError("Location can have at most 32 segments")
    return [validate_segment(seg) for seg in segments]


def _polygon_area(points: list[Point2D]) -> float:
    area = 0.0
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return abs(area) * 0.5


class SiteBounds(BaseModel):
    width_m: float = Field(gt=0, le=5000)
    height_m: float = Field(gt=0, le=5000)
    north_deg: float = Field(default=0.0, ge=-360, le=360)
    grid_m: float = Field(default=0.5, gt=0, le=50)


class Building(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=160)
    origin_m: Point2D
    rotation_deg: float = Field(default=0.0, ge=-360, le=360)
    footprint: list[Point2D] = Field(min_length=3, max_length=256)


class Level(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    building_id: str | None = Field(default=None, max_length=120)
    name: str = Field(min_length=1, max_length=160)
    ordinal: int = Field(default=0, ge=-20, le=100)
    elevation_m: float = Field(default=0.0, ge=-100, le=500)
    ceiling_height_m: float | None = Field(default=2.4, gt=0, le=50)
    path_prefix: list[str] = Field(default_factory=list, max_length=16)
    footprint: list[Point2D] | None = Field(default=None, min_length=3, max_length=256)


class Opening(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    kind: Literal["door", "window", "passage"]
    offset_m: float = Field(ge=0)
    width_m: float = Field(gt=0, le=50)
    swing: Literal["in-left", "in-right", "out-left", "out-right", "sliding", "none"] = "in-left"


class Wall(BaseModel):
    material: str | None = Field(default=None, max_length=64)
    id: str = Field(min_length=1, max_length=120)
    level_id: str = Field(min_length=1, max_length=120)
    a: Point2D
    b: Point2D
    thickness_m: float = Field(default=0.14, ge=0.01, le=2.0)
    kind: Literal["exterior", "interior", "fence", "retaining"] = "interior"
    openings: list[Opening] = Field(default_factory=list, max_length=64)


class Zone(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    level_id: str = Field(min_length=1, max_length=120)
    parent_id: str | None = Field(default=None, max_length=120)
    slug: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=160)
    kind: Literal[
        "living", "bedroom", "kitchen", "bath", "utility", "office",
        "garage", "hallway", "storage", "furniture", "rack",
        "lawn", "garden", "patio", "driveway", "deck", "outdoor", "custom",
    ] = "custom"
    color: str | None = Field(default=None, max_length=32)
    polygon: list[Point2D] = Field(min_length=3, max_length=256)


class Fixture(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    level_id: str = Field(min_length=1, max_length=120)
    kind: Literal[
        "stairs", "fireplace", "pillar",
        "sofa", "armchair", "tv", "table", "bed", "wardrobe",
        "counter", "stove", "sink", "fridge", "dishwasher", "washer",
        "toilet", "shower", "bathtub", "vanity",
        "desk", "shelf", "cabinet",
        "rack", "panel", "heater", "charger",
        "car", "tree", "grill", "pool",
    ]
    label: str = Field(default="", max_length=120)
    x_m: float
    y_m: float
    width_m: float = Field(gt=0, le=100)
    height_m: float = Field(gt=0, le=100)
    rotation_deg: float = Field(default=0.0, ge=-360, le=360)
    connects_level_id: str | None = Field(default=None, max_length=120)


class SitePlan(BaseModel):
    format: Literal["siteplan"] = "siteplan"
    version: Literal[1] = 1
    unit: Literal["m"] = "m"
    name: str = Field(default="Property Floor Plan", min_length=1, max_length=160)
    site: SiteBounds
    buildings: list[Building] = Field(default_factory=list, max_length=100)
    levels: list[Level] = Field(default_factory=list, max_length=200)
    walls: list[Wall] = Field(default_factory=list, max_length=5000)
    zones: list[Zone] = Field(default_factory=list, max_length=2000)
    fixtures: list[Fixture] = Field(default_factory=list, max_length=2000)


MountKind = Literal["floor", "shelf", "rack", "wall", "ceiling", "desk", "outdoor"]


class DevicePlacementInput(BaseModel):
    level_id: str = Field(min_length=1, max_length=120)
    x_m: float
    y_m: float
    z_m: float | None = Field(default=None, ge=-20, le=100)
    mount: MountKind | None = None
    attrs: dict[str, str] = Field(default_factory=dict)
    location_segments: list[str] = Field(min_length=1, max_length=32)


class DevicePlacement(DevicePlacementInput):
    record_id: str
    location_path: str
    updated_at: str


class FloorPlanSnapshot(BaseModel):
    plan: SitePlan | None = None
    orphaned: list[DevicePlacement] = Field(default_factory=list)
    placements: list[DevicePlacement] = Field(default_factory=list)
    updated_at: str | None = None
    updated_by: str | None = None
    plan_id: str | None = None
    revision: int | None = None
    editor_url: str | None = None
    managed_externally: bool = False
    stale: bool = False
    sync_error: str | None = None


def validate_plan(plan: SitePlan) -> SitePlan:
    buildings = {}
    for bld in plan.buildings:
        if bld.id in buildings:
            raise ValueError(f"Duplicate building ID {bld.id}")
        if _polygon_area(bld.footprint) <= 1e-6:
            raise ValueError(f"Building {bld.name} footprint must have non-zero area")
        buildings[bld.id] = bld

    levels = {}
    for lvl in plan.levels:
        if lvl.id in levels:
            raise ValueError(f"Duplicate level ID {lvl.id}")
        if lvl.building_id is not None and lvl.building_id not in buildings:
            raise ValueError(f"Level {lvl.id} references unknown building {lvl.building_id}")
        if lvl.footprint is not None and _polygon_area(lvl.footprint) <= 1e-6:
            raise ValueError(f"Level {lvl.name} footprint must have non-zero area")
        validate_segments(lvl.path_prefix, allow_empty=True)
        levels[lvl.id] = lvl

    wall_ids = set()
    for wall in plan.walls:
        if wall.id in wall_ids:
            raise ValueError(f"Duplicate wall ID {wall.id}")
        wall_ids.add(wall.id)
        if wall.level_id not in levels:
            raise ValueError(f"Wall {wall.id} references unknown level {wall.level_id}")
        length = math.hypot(wall.b[0] - wall.a[0], wall.b[1] - wall.a[1])
        if length <= 1e-4:
            raise ValueError(f"Wall {wall.id} must have non-zero length")
        opening_ids = set()
        for op in wall.openings:
            if op.id in opening_ids:
                raise ValueError(f"Duplicate opening ID {op.id} on wall {wall.id}")
            opening_ids.add(op.id)
            if op.offset_m + op.width_m > length + 1e-3:
                raise ValueError(f"Opening {op.id} exceeds length of wall {wall.id}")

    zones = {}
    for zone in plan.zones:
        if zone.id in zones:
            raise ValueError(f"Duplicate zone ID {zone.id}")
        if zone.level_id not in levels:
            raise ValueError(f"Zone {zone.id} references unknown level {zone.level_id}")
        validate_segment(zone.slug)
        if _polygon_area(zone.polygon) <= 1e-6:
            raise ValueError(f"Zone {zone.name} polygon must have non-zero area")
        zones[zone.id] = zone

    # Enforce acyclic zone hierarchy and unique resolved location paths per parent/level.
    resolved_paths: dict[str, str] = {}
    for zone in plan.zones:
        chain: list[str] = []
        seen: set[str] = set()
        cursor: Zone | None = zone
        while cursor is not None:
            if cursor.id in seen:
                raise ValueError(f"Cyclic zone parent chain involving {zone.id}")
            seen.add(cursor.id)
            chain.append(cursor.slug)
            if cursor.parent_id is not None:
                parent = zones.get(cursor.parent_id)
                if not parent:
                    raise ValueError(f"Zone {cursor.id} references unknown parent {cursor.parent_id}")
                if parent.level_id != cursor.level_id:
                    raise ValueError(f"Zone {cursor.id} parent must belong to the same level")
                cursor = parent
            else:
                cursor = None
        chain.reverse()
        segments = [*levels[zone.level_id].path_prefix, *chain]
        validate_segments(segments)
        dotted = ".".join(segments)
        if dotted in resolved_paths:
            raise ValueError(f"Duplicate location path {dotted!r} (zones {resolved_paths[dotted]} and {zone.id})")
        resolved_paths[dotted] = zone.id

    fixture_ids = set()
    for fix in plan.fixtures:
        if fix.id in fixture_ids:
            raise ValueError(f"Duplicate fixture ID {fix.id}")
        fixture_ids.add(fix.id)
        if fix.level_id not in levels:
            raise ValueError(f"Fixture {fix.id} references unknown level {fix.level_id}")
        if fix.connects_level_id is not None and fix.connects_level_id not in levels:
            raise ValueError(f"Fixture {fix.id} connects to unknown level {fix.connects_level_id}")

    return plan


def get_floorplan(db) -> tuple[SitePlan | None, str | None, str | None]:
    row = db.execute("SELECT payload, updated_at, updated_by FROM floorplans WHERE id=?", (PLAN_ID,)).fetchone()
    if not row:
        return None, None, None
    return SitePlan.model_validate_json(row["payload"]), row["updated_at"], row["updated_by"]


def save_floorplan(db, plan: SitePlan, actor: str, *, property_id: str | None = None) -> tuple[SitePlan, str]:
    validate_plan(plan)
    at = store.now()
    previous = db.execute("SELECT payload FROM floorplans WHERE id=?", (PLAN_ID,)).fetchone()
    encoded = plan.model_dump_json()
    db.execute(
        """INSERT INTO floorplans (id, version, payload, updated_at, updated_by)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET version=excluded.version, payload=excluded.payload,
        updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
        (PLAN_ID, plan.version, encoded, at, actor),
    )
    # Legacy placements belong to the first synchronized property.
    old_id = db.execute("SELECT property_id FROM floorplans WHERE id=?", (PLAN_ID,)).fetchone()[0]
    current = property_id or old_id or ""
    if not old_id and current:
        db.execute("UPDATE parked_placements SET property_id=? WHERE property_id=''", (current,))
    db.execute("UPDATE floorplans SET property_id=?, sync_info=NULL WHERE id=?", (current, PLAN_ID))
    valid_levels = {lvl.id for lvl in plan.levels}
    for row in db.execute("SELECT * FROM device_placements").fetchall():
        if (old_id and old_id != current) or row["level_id"] not in valid_levels:
            db.execute("INSERT OR REPLACE INTO parked_placements VALUES (?,?,?)",
                       (old_id or current, row["record_id"], json.dumps(dict(row))))
            db.execute("DELETE FROM device_placements WHERE record_id=?", (row["record_id"],))
    for row in db.execute("SELECT * FROM parked_placements WHERE property_id=?", (current,)).fetchall():
        data = json.loads(row["payload"])
        if data["level_id"] in valid_levels:
            db.execute("""INSERT OR IGNORE INTO device_placements
                (record_id,level_id,x_m,y_m,z_m,mount,attrs,location_path,location_segments,updated_at)
                VALUES (:record_id,:level_id,:x_m,:y_m,:z_m,:mount,:attrs,:location_path,:location_segments,:updated_at)""", data)
            db.execute("DELETE FROM parked_placements WHERE property_id=? AND record_id=?", (current, row["record_id"]))
    store.audit(db, actor, "edit-floorplan", PLAN_ID, previous["payload"] if previous else None, encoded)
    return plan, at


def delete_floorplan(db, actor: str) -> bool:
    previous = db.execute("SELECT payload FROM floorplans WHERE id=?", (PLAN_ID,)).fetchone()
    placement_count = db.execute("SELECT COUNT(*) FROM device_placements").fetchone()[0]
    if not previous and placement_count == 0:
        return False
    db.execute("DELETE FROM floorplans WHERE id=?", (PLAN_ID,))
    db.execute("DELETE FROM device_placements")
    store.audit(db, actor, "delete-floorplan", PLAN_ID, previous["payload"] if previous else None, None)
    return True


def _placement_from_row(row) -> DevicePlacement:
    raw_attrs = row["attrs"] if "attrs" in row.keys() and row["attrs"] else "{}"
    return DevicePlacement(
        record_id=row["record_id"],
        level_id=row["level_id"],
        x_m=row["x_m"],
        y_m=row["y_m"],
        z_m=row["z_m"],
        mount=row["mount"],
        attrs=json.loads(raw_attrs),
        location_path=row["location_path"],
        location_segments=json.loads(row["location_segments"]),
        updated_at=row["updated_at"],
    )


def list_placements(db) -> list[DevicePlacement]:
    return [
        _placement_from_row(row)
        for row in db.execute("SELECT * FROM device_placements ORDER BY location_path, record_id")
    ]


def placements_by_record(db) -> dict[str, dict]:
    return {
        row["record_id"]: _placement_from_row(row).model_dump()
        for row in db.execute("SELECT * FROM device_placements")
    }


def set_placement(db, record_id: str, payload: DevicePlacementInput, actor: str) -> DevicePlacement:
    segments = validate_segments(payload.location_segments)
    attrs = normalize_attrs(payload.attrs)
    plan, _, _ = get_floorplan(db)
    if plan and not any(lvl.id == payload.level_id for lvl in plan.levels):
        raise ValueError(f"Unknown floor plan level {payload.level_id}")
    if not (math.isfinite(payload.x_m) and math.isfinite(payload.y_m)):
        raise ValueError("Coordinates must be finite numbers")
    if payload.z_m is not None and not math.isfinite(payload.z_m):
        raise ValueError("Elevation z_m must be finite")
    location_path = ".".join(segments)
    at = store.now()
    previous = db.execute("SELECT * FROM device_placements WHERE record_id=?", (record_id,)).fetchone()
    db.execute(
        """INSERT INTO device_placements
        (record_id, level_id, x_m, y_m, z_m, mount, attrs, location_path, location_segments, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(record_id) DO UPDATE SET
        level_id=excluded.level_id, x_m=excluded.x_m, y_m=excluded.y_m, z_m=excluded.z_m,
        mount=excluded.mount, attrs=excluded.attrs, location_path=excluded.location_path,
        location_segments=excluded.location_segments, updated_at=excluded.updated_at""",
        (record_id, payload.level_id, payload.x_m, payload.y_m, payload.z_m, payload.mount,
         json.dumps(attrs), location_path, json.dumps(segments), at),
    )
    db.execute("""DELETE FROM parked_placements WHERE record_id=? AND property_id=(
        SELECT property_id FROM floorplans WHERE id=?)""", (record_id, PLAN_ID))
    saved = DevicePlacement(
        record_id=record_id,
        level_id=payload.level_id,
        x_m=payload.x_m,
        y_m=payload.y_m,
        z_m=payload.z_m,
        mount=payload.mount,
        attrs=attrs,
        location_path=location_path,
        location_segments=segments,
        updated_at=at,
    )
    before_json = _placement_from_row(previous).model_dump_json() if previous else None
    store.audit(db, actor, "place-device", record_id, before_json, saved.model_dump_json())
    return saved


def delete_placement(db, record_id: str, actor: str) -> bool:
    previous = db.execute("SELECT * FROM device_placements WHERE record_id=?", (record_id,)).fetchone()
    if not previous:
        return False
    db.execute("DELETE FROM device_placements WHERE record_id=?", (record_id,))
    store.audit(db, actor, "unplace-device", record_id, _placement_from_row(previous).model_dump_json(), None)
    return True


def sync_from_upstream(db, *, force: bool = False, client: httpx.Client | None = None) -> tuple[bool, str | None]:
    """Pulls the latest floor plan from HOMENET_SITEPLAN_URL into local SQLite cache.

    Returns (stale, error_message). Never raises on network failure so homenet continues
    serving its cached SQLite copy if the central siteplan service is temporarily down.
    """
    endpoint = upstream_url()
    if not endpoint:
        return False, None

    token = os.environ.get("HOMENET_SITEPLAN_TOKEN", "").strip()
    now_mono = time.monotonic()

    with _sync_lock:
        if _sync_state["url"] != endpoint:
            _sync_state.update({"url": endpoint, "etag": None, "plan_id": None, "revision": None, "last_check": 0.0})

        cached_plan, _, _ = get_floorplan(db)
        row = db.execute("SELECT sync_info FROM floorplans WHERE id=?", (PLAN_ID,)).fetchone()
        info = json.loads(row[0]) if row and row[0] else {}
        if info.get("endpoint") != store.digest(endpoint):
            info = {}
        if not info or _sync_state["etag"] != info.get("etag"):
            _sync_state["last_check"] = 0.0
        _sync_state.update(etag=info.get("etag"), plan_id=info.get("plan_id"), revision=info.get("revision"))
        if not force and cached_plan is not None and (now_mono - float(_sync_state["last_check"])) < SYNC_TTL_SECONDS:
            return False, None

        headers: dict[str, str] = {"X-Siteplan-Consumer": "cq_homenet"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if cached_plan is not None and _sync_state["etag"]:
            headers["If-None-Match"] = str(_sync_state["etag"])

        _sync_state["last_check"] = 0.0
        own_client = client is None
        http = client or httpx.Client(timeout=8.0)
        try:
            resp = http.get(endpoint, headers=headers)
        except Exception as exc:
            return True, str(exc)
        finally:
            if own_client:
                http.close()

        if resp.status_code == 304 and "If-None-Match" in headers:
            _sync_state["last_check"] = time.monotonic()
            return False, None
        if resp.status_code != 200:
            return True, f"Upstream returned HTTP {resp.status_code}"

        try:
            body = resp.json()
            if isinstance(body, dict) and "plan" in body:
                raw_plan = body.get("plan")
                plan_id = body.get("plan_id") or body.get("id")
                revision = body.get("revision")
            else:
                raw_plan = body
                plan_id = None
                revision = None

            if raw_plan is None or (plan_id is not None and not isinstance(plan_id, str)):
                raise ValueError("Invalid plan envelope")
            if revision is not None and type(revision) is not int:
                raise ValueError("Invalid revision")
            parsed = validate_plan(SitePlan.model_validate(raw_plan))
        except Exception as exc:
            return True, f"Invalid siteplan from upstream: {exc}"

        encoded = parsed.model_dump_json()
        prev_row = db.execute("SELECT payload,property_id FROM floorplans WHERE id=?", (PLAN_ID,)).fetchone()
        if not prev_row or prev_row["property_id"] != (plan_id or store.digest(endpoint)) or prev_row["payload"] != encoded:
            save_floorplan(db, parsed, "siteplan-sync", property_id=plan_id or store.digest(endpoint))
        info = dict(etag=resp.headers.get("etag"), plan_id=plan_id, revision=revision)
        db.execute("UPDATE floorplans SET sync_info=? WHERE id=?",
                   (json.dumps(dict(info, endpoint=store.digest(endpoint))), PLAN_ID))
        _sync_state.update(**info, last_check=time.monotonic())
        return False, None


def snapshot(db, *, force_sync: bool = False, client: httpx.Client | None = None) -> FloorPlanSnapshot:
    managed = upstream_configured()
    stale = False
    sync_error = None
    if managed:
        stale, sync_error = sync_from_upstream(db, force=force_sync, client=client)
    plan, updated_at, updated_by = get_floorplan(db)
    plan_id = _sync_state["plan_id"] if managed and isinstance(_sync_state["plan_id"], str) else None
    revision = _sync_state["revision"] if managed and isinstance(_sync_state["revision"], int) else None
    return FloorPlanSnapshot(
        plan=plan,
        placements=list_placements(db),
        orphaned=[_placement_from_row(json.loads(row[0])) for row in db.execute(
            "SELECT payload FROM parked_placements WHERE property_id=(SELECT property_id FROM floorplans WHERE id=?)",
            (PLAN_ID,))],
        updated_at=updated_at,
        updated_by=updated_by,
        plan_id=plan_id,
        revision=revision,
        editor_url=editor_url(plan_id) if managed else None,
        managed_externally=managed,
        stale=stale,
        sync_error=sync_error,
    )
