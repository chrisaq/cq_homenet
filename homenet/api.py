import asyncio
import json
from ipaddress import IPv4Address
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pwdlib import PasswordHash
from pydantic import BaseModel, Field

from homenet_tools.models import Capture

from . import floorplan, oui, push, review, store
from .store import Entry, Kind, Record

passwords = PasswordHash.recommended()
dummy_password = passwords.hash(secrets.token_urlsafe(32))
COOKIE = "homenet_session"
bearer = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app):
    from .collect import poll
    with suppress(OSError, sqlite3.Error):
        store.configure_database()
    task = asyncio.create_task(poll())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Homelab Network API", version="1.0.0", lifespan=lifespan,
              docs_url="/api/v1/docs", openapi_url="/api/v1/openapi.json", redoc_url=None)


@app.middleware("http")
async def security_and_limits(request: Request, call_next):
    max_bytes = int(os.environ.get("HOMENET_MAX_BODY_BYTES", str(16 * 1024 * 1024)))
    if request.method in {"POST", "PUT", "PATCH"}:
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > max_bytes:
            return JSONResponse({"detail": "Request body too large"}, status_code=413)
        body = await request.body()
        if len(body) > max_bytes:
            return JSONResponse({"detail": "Request body too large"}, status_code=413)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.url.path == "/api/v1/docs":
        csp = ("default-src 'self'; img-src 'self' data: https://fastapi.tiangolo.com; "
               "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
               "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net")
    else:
        csp = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'"
    response.headers.setdefault("Content-Security-Policy", csp)
    return response


class Login(BaseModel):
    username: str = Field(max_length=128)
    password: str = Field(max_length=1024)


class Identity(BaseModel):
    username: str
    role: str


class PhysicalLocation(BaseModel):
    record_id: str
    location_id: str | None


class Identify(BaseModel):
    host_id: str | None = None
    name: str | None = Field(default=None, max_length=250)


class Evidence(BaseModel):
    scope: str
    mac: str
    method: str
    ip: str | None
    name: str | None
    attachment: str | None
    vlan: int | None
    dataset: str
    first_seen: str
    last_seen: str
    active: bool = True


class Sighting(BaseModel):
    id: str
    scope: str
    mac: str
    vendor: str | None = None
    locally_administered: bool = False
    last_seen: str
    host_id: str | None
    candidates: list[str]
    evidence: list[Evidence]


class OuiLookup(BaseModel):
    query: str
    prefix: str
    mac: str | None = None
    vendor: str | None = None
    locally_administered: bool = False
    multicast: bool = False


class Source(BaseModel):
    id: str
    status: str
    attempted_at: str | None
    collected_at: str | None
    detail: str | None
    interval_seconds: int | None
    coverage: str | None
    origin: str


class Edge(BaseModel):
    id: str
    source: str
    target: str
    relation: str
    record_id: str
    status: str


class Topology(BaseModel):
    nodes: list[Entry]
    edges: list[Edge]


class Snapshot(BaseModel):
    as_of: str
    records: list[Entry]
    sightings: list[Sighting]
    sources: list[Source]
    topology: Topology


class ImportSelection(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=30)


class ImportApproval(ImportSelection):
    revision: str
    removals: set[str] = Field(default_factory=set)
    replacements: set[str] = Field(default_factory=set)


class ExportSelection(BaseModel):
    ids: list[str] | None = Field(default=None, max_length=1000)


class RuleSnapshot(BaseModel):
    exported_at: datetime
    coverage: str = Field(min_length=1, max_length=250)
    records: list[Record] = Field(max_length=5000)


def write_header(request: Request):
    if request.headers.get("X-Homenet-Write") != "1" or request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "Same-origin write required")
    origin = request.headers.get("origin")
    public_origin = os.environ.get("HOMENET_ORIGIN", str(request.base_url).rstrip("/"))
    if origin and origin != public_origin:
        raise HTTPException(403, "Same-origin write required")


def identity(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)):
    with store.connect() as db:
        if auth:
            row = db.execute("SELECT label FROM tokens WHERE digest=?",
                             (store.digest(auth.credentials),)).fetchone()
            if row:
                return Identity(username=row["label"], role="service")
        elif cookie := request.cookies.get(COOKIE):
            row = db.execute("""SELECT users.username,role FROM sessions JOIN users USING(username)
                WHERE digest=? AND expires_at>?""", (store.digest(cookie), store.now())).fetchone()
            if row:
                return Identity(**dict(row))
    raise HTTPException(401, "Authentication required", headers={"WWW-Authenticate": "Bearer"})


def admin(user: Identity = Depends(identity), _: None = Depends(write_header)):
    if user.role != "admin":
        raise HTTPException(403, "Admin access required")
    return user


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    try:
        with store.connect() as db:
            db.execute("SELECT 1 FROM sources LIMIT 1")
    except OSError:
        raise HTTPException(503, "Database unavailable")
    except sqlite3.Error:
        raise HTTPException(503, "Database unavailable")
    return {"status": "ok"}


@app.post("/api/v1/session", dependencies=[Depends(write_header)])
def login(payload: Login, response: Response) -> Identity:
    with store.connect() as db:
        row = db.execute("SELECT * FROM users WHERE username=?", (payload.username,)).fetchone()
    if not passwords.verify(payload.password, row["password"] if row else dummy_password) or not row:
        raise HTTPException(401, "Invalid credentials")
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(UTC) + timedelta(hours=12)).isoformat(timespec="seconds")
    with store.connect(write=True) as db:
        current = db.execute("SELECT password,role FROM users WHERE username=?", (payload.username,)).fetchone()
        if not current or current["password"] != row["password"]:
            raise HTTPException(401, "Invalid credentials")
        db.execute("DELETE FROM sessions WHERE expires_at<=?", (store.now(),))
        db.execute("INSERT INTO sessions VALUES (?,?,?)", (store.digest(token), payload.username, expires))
    response.set_cookie(COOKIE, token, max_age=43200, httponly=True, samesite="strict",
                        secure=os.environ.get("HOMENET_INSECURE_COOKIE") != "1")
    return Identity(username=payload.username, role=current["role"])


@app.get("/api/v1/session")
def session(user: Identity = Depends(identity)) -> Identity:
    return user


@app.delete("/api/v1/session", dependencies=[Depends(write_header)])
def logout(request: Request, response: Response):
    if cookie := request.cookies.get(COOKIE):
        with store.connect(write=True) as db:
            db.execute("DELETE FROM sessions WHERE digest=?", (store.digest(cookie),))
    response.delete_cookie(COOKIE, httponly=True, samesite="strict",
                           secure=os.environ.get("HOMENET_INSECURE_COOKIE") != "1")
    return {"status": "ok"}


def topology(rows):
    reported = {(item.data.get("family", 4), item.refs.get("interface")): item for item in rows
                if item.kind == "egress" and item.dataset != "local"}
    active = []
    for item in rows:
        if item.data.get("retired"):
            continue
        if item.kind == "egress" and item.dataset == "local":
            upstream = reported.get((item.data.get("family", 4), item.refs.get("interface")))
            if upstream and (upstream.data.get("nat_status") in {"resolved", "multiple", "not_applicable", "disabled"}
                             or not item.data.get("nat_addresses")):
                continue
            if not item.data.get("nat_addresses"):
                item = item.model_copy(update={"data": {**item.data, "nat_status": "undefined"}})
        active.append(item)
    rows = active
    indices = {item.id: item for item in rows}
    edges = []
    for item in rows:
        status = str(item.data.get("status") or ("documented" if item.dataset in {"wiki", "local"} else "reported"))
        if item.kind == "cable" and "a" in item.refs and "b" in item.refs:
            a, b = item.refs["a"], item.refs["b"]
            if a in indices and b in indices:
                edges.append(Edge(id=item.id, source=a, target=b, relation="cable",
                                  record_id=item.id, status=status))
            continue
        for relation, target in item.refs.items():
            if target in indices:
                edges.append(Edge(id=f"{item.id}/{relation}", source=item.id, target=target,
                                  relation=relation, record_id=item.id, status=status))
    return Topology(nodes=rows, edges=edges)


def sources(db):
    result = []
    for row in db.execute("SELECT * FROM sources ORDER BY id"):
        item = Source(**dict(row))
        if item.status == "ok" and item.collected_at and item.interval_seconds:
            age = datetime.now(UTC) - datetime.fromisoformat(item.collected_at)
            if age.total_seconds() > item.interval_seconds * 3:
                item.status = "stale"
        result.append(item)
    return result


@app.get("/api/v1/overview", dependencies=[Depends(identity)])
def overview() -> Snapshot:
    with store.connect() as db:
        rows = store.entries(db)
        return Snapshot(as_of=store.now(), records=rows, sightings=store.host_sightings(db, rows),
                        sources=sources(db), topology=topology(rows))


@app.get("/api/v1/sources", dependencies=[Depends(identity)])
def source_list() -> list[Source]:
    with store.connect() as db:
        return sources(db)


@app.get("/api/v1/topology", dependencies=[Depends(identity)])
def topology_view() -> Topology:
    with store.connect() as db:
        return topology(store.entries(db))


@app.get("/api/v1/sightings", dependencies=[Depends(identity)])
def sightings(unidentified: bool = False) -> list[Sighting]:
    with store.connect() as db:
        rows = store.host_sightings(db, store.entries(db))
        return [row for row in rows if not unidentified or not row["host_id"]]


@app.get("/api/v1/oui/lookup", dependencies=[Depends(identity)])
def oui_lookup(q: str = Query(..., min_length=6, max_length=64)) -> OuiLookup:
    try:
        return OuiLookup(**oui.lookup(q))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/v1/inventory", dependencies=[Depends(identity)])
def inventory(kind: Kind | None = None, q: str = Query("", max_length=200),
              offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=1000)) -> list[Entry]:
    with store.connect() as db:
        rows = store.entries(db)
        needle = q.casefold().strip()
        filtered = [row for row in rows if (kind is None or row.kind == kind)
                    and (not needle or needle in row.model_dump_json().casefold())]
        return filtered[offset:offset + limit]


@app.get("/api/v1/inventory/{identifier:path}", dependencies=[Depends(identity)])
def detail(identifier: str) -> Entry:
    with store.connect() as db:
        row = store.entry(db, identifier)
        if row:
            return row
    raise HTTPException(404, "Record not found")


@app.get("/api/v1/floorplan", dependencies=[Depends(identity)])
def get_floorplan_view() -> floorplan.FloorPlanSnapshot:
    with store.connect(write=floorplan.upstream_configured()) as db:
        return floorplan.snapshot(db)


@app.post("/api/v1/floorplan/sync")
def sync_floorplan_view(_user: Identity = Depends(admin)) -> floorplan.FloorPlanSnapshot:
    with store.connect(write=True) as db:
        snap = floorplan.snapshot(db, force_sync=True)
    if snap.stale and snap.sync_error:
        raise HTTPException(502, f"SitePlan sync failed: {snap.sync_error}")
    return snap


@app.put("/api/v1/floorplan")
def put_floorplan(payload: floorplan.SitePlan, user: Identity = Depends(admin)) -> floorplan.FloorPlanSnapshot:
    try:
        with store.connect(write=True) as db:
            saved, updated_at = floorplan.save_floorplan(db, payload, user.username)
            return floorplan.FloorPlanSnapshot(
                plan=saved,
                placements=floorplan.list_placements(db),
                updated_at=updated_at,
                updated_by=user.username,
            )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.delete("/api/v1/floorplan")
def delete_floorplan_view(user: Identity = Depends(admin)) -> floorplan.FloorPlanSnapshot:
    with store.connect(write=True) as db:
        floorplan.delete_floorplan(db, user.username)
    return floorplan.FloorPlanSnapshot(plan=None, placements=[], updated_at=None, updated_by=None)


@app.put("/api/v1/placements/{record_id:path}")
def put_placement(record_id: str, payload: floorplan.DevicePlacementInput,
                  user: Identity = Depends(admin)) -> floorplan.DevicePlacement:
    with store.connect(write=True) as db:
        item = store.entry(db, record_id)
        if not item or item.kind not in store.PHYSICAL_KINDS:
            raise HTTPException(404, "Physical inventory record not found")
        try:
            return floorplan.set_placement(db, item.id, payload, user.username)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


@app.delete("/api/v1/placements/{record_id:path}")
def remove_placement(record_id: str, user: Identity = Depends(admin)):
    with store.connect(write=True) as db:
        if not floorplan.delete_placement(db, record_id, user.username):
            raise HTTPException(404, "Placement not found")
    return {"status": "ok"}


@app.put("/api/v1/physical-location")
def assign_location(payload: PhysicalLocation, user: Identity = Depends(admin)) -> PhysicalLocation:
    with store.connect(write=True) as db:
        entries = {item.id: item for item in store.entries(db)}
        item = entries.get(payload.record_id)
        if not item or item.kind not in store.PHYSICAL_KINDS:
            raise HTTPException(404, "Physical inventory record not found")
        if payload.location_id is not None:
            location = entries.get(payload.location_id)
            if not location or location.kind != "location":
                raise HTTPException(422, "Choose an existing location")
            db.execute("""INSERT INTO physical_locations VALUES (?,?)
                ON CONFLICT(record_id) DO UPDATE SET location_id=excluded.location_id""",
                (item.id, location.id))
        else:
            db.execute("DELETE FROM physical_locations WHERE record_id=?", (item.id,))
        if item.location_id != payload.location_id:
            store.audit(db, user.username, "assign-location", item.id,
                        json.dumps(item.location_id), json.dumps(payload.location_id))
    return payload


@app.put("/api/v1/inventory/{identifier:path}")
def edit(identifier: str, item: Record, user: Identity = Depends(admin)) -> Record:
    if identifier != item.id or item.kind not in store.LOCAL_KINDS:
        raise HTTPException(422, "Only local inventory records can be edited")
    store.strip_imported_location(item)
    try:
        store.validate_records([item])
        if item.kind == "egress":
            addresses = item.data.get("nat_addresses", [])
            if not isinstance(addresses, list) or len(addresses) > 1 or any(not isinstance(x, str) for x in addresses):
                raise ValueError("Enter one IPv4 NAT address or leave it blank")
            try:
                addresses = [str(IPv4Address(address)) for address in addresses]
            except ValueError as exc:
                raise ValueError("Enter a valid IPv4 NAT address") from exc
            item.data.update(family=4, nat_addresses=addresses,
                             nat_status="resolved" if addresses else "undefined")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    with store.connect(write=True) as db:
        existing = {row.id: row for row in store.entries(db)}
        previous = existing.get(item.id)
        if any(ref not in existing or ref == item.id for ref in item.refs.values()):
            raise HTTPException(422, "Reference does not name another existing inventory record")
        if item.kind == "egress":
            iface = existing.get(item.refs.get("interface", ""))
            if not iface or iface.kind != "interface" or "device" not in iface.refs:
                raise HTTPException(422, "Manual Internet egress requires a router interface")
            item.refs = {"interface": iface.id, "device": iface.refs["device"]}
        if item.kind == "cable":
            ends = [item.refs.get(side) for side in ("a", "b")]
            if None in ends or ends[0] == ends[1] or any(
                existing[end].kind not in {"port", "jack"} for end in ends
            ):
                raise HTTPException(422, "A cable requires two different physical endpoints")
            if item.data.get("status") != "planned" and not item.data.get("retired") and any(
                row.kind == "cable" and row.id != item.id
                and row.data.get("status") != "planned" and not row.data.get("retired")
                and bool(set(ends) & {row.refs.get("a"), row.refs.get("b")})
                for row in existing.values()
            ):
                raise HTTPException(409, "An endpoint is already cabled")
        has_upstream = db.execute("SELECT 1 FROM records WHERE dataset<>'local' AND id=? LIMIT 1", (item.id,)).fetchone()
        if has_upstream and item.kind in {"device", "port", "interface"}:
            for field in review.MEASUREMENTS:
                item.data.pop(field, None)
        store.insert(db, "local", item, store.now())
        store.audit(db, user.username, "edit", item.id,
                    previous.model_dump_json() if previous else None, item.model_dump_json())
    return item


class CableConnectRequest(BaseModel):
    endpoint_a: str
    endpoint_b: str
    side_a: Literal["front", "rear"] | None = None
    side_b: Literal["front", "rear"] | None = None
    status: Literal["documented", "planned"] = "documented"
    name: str | None = None
    replace: bool = False


def _active_cables_for(existing: dict[str, Record], endpoint_id: str) -> list[Record]:
    return [
        row for row in existing.values()
        if row.kind == "cable"
        and row.data.get("status") != "planned"
        and not row.data.get("retired")
        and endpoint_id in {row.refs.get("a"), row.refs.get("b")}
    ]


def _resolve_sided_endpoint(
    db: sqlite3.Connection,
    existing: dict[str, Record],
    endpoint_id: str,
    side: Literal["front", "rear"] | None,
    now: str,
    username: str,
) -> str:
    ep = existing.get(endpoint_id)
    if not ep or ep.kind not in {"port", "jack"}:
        raise HTTPException(422, f"Endpoint {endpoint_id} must be an existing port or jack")
    if side is None:
        return ep.id

    is_panel_port = ep.kind == "port" and "panel" in ep.refs
    is_jack = ep.kind == "jack"
    if not (is_panel_port or is_jack):
        return ep.id

    # Locate front/rear pair via pass_through link
    if ep.refs.get("pass_through") and ep.refs["pass_through"] in existing:
        front = existing[ep.refs["pass_through"]]
        rear: Record | None = ep
    else:
        front = ep
        rear = next(
            (row for row in existing.values()
             if row.kind == ep.kind and row.refs.get("pass_through") == front.id and not row.data.get("retired")),
            None,
        )

    if side == "front":
        # If a single-sided wall jack is already cabled on its in-wall run, split out a rear pass-through
        # termination and move the existing cable to the rear so the front side is free for a room device.
        if is_jack and rear is None:
            active_on_front = _active_cables_for(existing, front.id)
            if active_on_front:
                rear_id = f"{front.id}/rear"
                while rear_id in existing:
                    rear_id = f"{rear_id}-{uuid4().hex[:4]}"
                rear = Record(
                    id=rear_id,
                    kind="jack",
                    name=f"{front.name} rear",
                    data={"side": "rear"},
                    refs={"pass_through": front.id},
                )
                store.insert(db, "local", rear, now)
                store.audit(db, username, "edit", rear.id, None, rear.model_dump_json())
                existing[rear.id] = rear
                existing_cable = active_on_front[0]
                prev_json = existing_cable.model_dump_json()
                updated_refs = {
                    k: (rear.id if v == front.id else v)
                    for k, v in existing_cable.refs.items()
                }
                moved = existing_cable.model_copy(update={"refs": updated_refs})
                store.insert(db, "local", moved, now)
                store.audit(db, username, "edit", moved.id, prev_json, moved.model_dump_json())
                existing[moved.id] = moved
        return front.id

    # side == "rear"
    if rear is not None:
        return rear.id

    base_id = front.id[:-6] if front.id.endswith("/front") else front.id
    rear_id = f"{base_id}/rear"
    while rear_id in existing:
        rear_id = f"{rear_id}-{uuid4().hex[:4]}"
    if is_panel_port:
        rear_data: dict[str, object] = {"side": "rear"}
        if front.data.get("label"):
            rear_data["label"] = front.data["label"]
        rear = Record(
            id=rear_id,
            kind="port",
            name=front.name,
            data=rear_data,
            refs={"panel": front.refs["panel"], "pass_through": front.id},
        )
    else:
        rear = Record(
            id=rear_id,
            kind="jack",
            name=f"{front.name} rear",
            data={"side": "rear"},
            refs={"pass_through": front.id},
        )
    store.insert(db, "local", rear, now)
    store.audit(db, username, "edit", rear.id, None, rear.model_dump_json())
    existing[rear.id] = rear
    return rear.id


def _endpoint_display(existing: dict[str, Record], endpoint_id: str) -> str:
    ep = existing.get(endpoint_id)
    if not ep:
        return endpoint_id
    owner_id = ep.refs.get("device") or ep.refs.get("panel")
    owner = existing.get(owner_id) if owner_id else None
    side = f" {ep.data['side']}" if ep.data.get("side") else ""
    return f"{owner.name} {ep.name}{side}" if owner else f"{ep.name}{side}"


@app.post("/api/v1/cables/connect")
def connect_cable(body: CableConnectRequest, user: Identity = Depends(admin)) -> Record:
    now = store.now()
    with store.connect(write=True) as db:
        existing = {row.id: row for row in store.entries(db)}
        end_a = _resolve_sided_endpoint(db, existing, body.endpoint_a, body.side_a, now, user.username)
        end_b = _resolve_sided_endpoint(db, existing, body.endpoint_b, body.side_b, now, user.username)
        if end_a == end_b:
            raise HTTPException(422, "A cable requires two different physical endpoints")

        if body.replace and body.status != "planned":
            for old in _active_cables_for(existing, end_a):
                if db.execute("SELECT 1 FROM records WHERE dataset='local' AND id=?", (old.id,)).fetchone():
                    db.execute("DELETE FROM records WHERE dataset='local' AND id=?", (old.id,))
                    store.audit(db, user.username, "delete", old.id, old.model_dump_json(), None)
                    existing.pop(old.id, None)

        if body.status != "planned":
            for ep_id in (end_a, end_b):
                if _active_cables_for(existing, ep_id):
                    raise HTTPException(409, f"Endpoint {_endpoint_display(existing, ep_id)} is already cabled")

        cable_name = (body.name or "").strip() or f"{_endpoint_display(existing, end_a)} to {_endpoint_display(existing, end_b)}"
        slug_a = end_a.split(":", 1)[-1]
        slug_b = end_b.split(":", 1)[-1]
        cable_id = f"cable:{slug_a}-{slug_b}"[:191]
        if cable_id in existing:
            cable_id = f"cable:{uuid4().hex[:12]}"
        cable = Record(
            id=cable_id,
            kind="cable",
            name=cable_name,
            data={"status": body.status},
            refs={"a": end_a, "b": end_b},
        )
        store.insert(db, "local", cable, now)
        store.audit(db, user.username, "edit", cable.id, None, cable.model_dump_json())
    return cable


@app.delete("/api/v1/inventory/{identifier:path}/identified-mac/{mac}")
def unlink_identified_mac(identifier: str, mac: str, user: Identity = Depends(admin)) -> Record:
    normalized = store.normalized_mac(mac)
    if not normalized:
        raise HTTPException(422, "Invalid MAC address")
    with store.connect(write=True) as db:
        row = db.execute("SELECT payload FROM records WHERE dataset='local' AND id=?", (identifier,)).fetchone()
        if not row:
            raise HTTPException(404, "Local record not found")
        item = store.strip_imported_location(store.raw_record(row))
        existing = list(item.data.get("identified_macs", []))
        if normalized not in existing:
            raise HTTPException(404, "MAC is not explicitly linked to this record")
        remaining = [value for value in existing if value != normalized]
        if remaining:
            item.data["identified_macs"] = remaining
        else:
            item.data.pop("identified_macs", None)
        store.insert(db, "local", item, store.now())
        store.audit(db, user.username, "unlink-mac", item.id, row["payload"], item.model_dump_json())
    return item


@app.delete("/api/v1/inventory/{identifier:path}")
def remove(identifier: str, user: Identity = Depends(admin)):
    with store.connect(write=True) as db:
        local_row = db.execute("SELECT payload FROM records WHERE dataset='local' AND id=?", (identifier,)).fetchone()
        wiki_row = db.execute("SELECT payload FROM records WHERE dataset='wiki' AND id=?", (identifier,)).fetchone()
        has_collector = db.execute(
            "SELECT 1 FROM records WHERE dataset NOT IN ('local', 'wiki') AND id=?", (identifier,),
        ).fetchone()
        if local_row and has_collector:
            db.execute("DELETE FROM records WHERE dataset='local' AND id=?", (identifier,))
            store.audit(db, user.username, "remove", identifier, local_row["payload"])
            return {"status": "ok"}
        target_row = local_row or wiki_row
        if not target_row or has_collector:
            raise HTTPException(404, "Local or wiki record not found")
        if store.raw_record(target_row).kind not in store.LOCAL_KINDS:
            raise HTTPException(422, "This record kind cannot be deleted")
        rows = store.entries(db)
        if any(identifier in item.refs.values() for item in rows):
            raise HTTPException(409, "Record still has references")
        db.execute("DELETE FROM records WHERE dataset IN ('local', 'wiki') AND id=?", (identifier,))
        db.execute("DELETE FROM physical_locations WHERE record_id=?", (identifier,))
        db.execute("DELETE FROM parked_placements WHERE record_id=?", (identifier,))
        db.execute("DELETE FROM device_placements WHERE record_id=?", (identifier,))
        store.audit(db, user.username, "remove", identifier, target_row["payload"])
    return {"status": "ok"}


@app.post("/api/v1/sightings/{identifier}/identify")
def identify(identifier: str, payload: Identify, user: Identity = Depends(admin)) -> Record:
    with store.connect(write=True) as db:
        rows = store.entries(db)
        sighting = next((row for row in store.host_sightings(db, rows) if row["id"] == identifier), None)
        if not sighting:
            raise HTTPException(404, "Sighting not found")
        target = next((row for row in rows if row.id == payload.host_id and row.kind in {"host", "device"}), None)
        if payload.host_id and not target:
            raise HTTPException(422, "Host or device not found")
        if target and target.data.get("scope", "homelab") != sighting["scope"]:
            raise HTTPException(422, "Host belongs to a different scope")
        if not target and not (payload.name or "").strip():
            raise HTTPException(422, "A name or existing host is required")
        for row in rows:
            if (row.id != payload.host_id and row.data.get("scope", "homelab") == sighting["scope"]
                    and sighting["mac"] in row.data.get("identified_macs", [])):
                raise HTTPException(409, "MAC is already explicitly linked")
        if target:
            local_row = db.execute("SELECT payload FROM records WHERE dataset='local' AND id=?", (target.id,)).fetchone()
            if local_row:
                item = store.strip_imported_location(store.raw_record(local_row))
            else:
                data = {"identified_macs": list(target.data.get("identified_macs", []))}
                if target.data.get("scope") and target.data.get("scope") != "homelab":
                    data["scope"] = target.data["scope"]
                item = Record(id=target.id, kind=target.kind, name=target.name, refs={}, data=data)
        else:
            item = store.record("host", payload.name.strip(), uuid4().hex, scope=sighting["scope"])
        item.data["identified_macs"] = sorted({*item.data.get("identified_macs", []), sighting["mac"]})
        store.insert(db, "local", item, store.now())
        store.audit(db, user.username, "identify", item.id,
                    target.model_dump_json() if target else None, item.model_dump_json())
    return item


@app.post("/api/v1/import/firewall")
def firewall_snapshot(payload: RuleSnapshot, user: Identity = Depends(admin)):
    if payload.exported_at.utcoffset() is None or any(
        item.kind not in {"rule", "alias"} for item in payload.records
    ):
        raise HTTPException(422, "Provide dated rule and alias records")
    capture = Capture(source="snapshot:opnsense-firewall", captured_at=payload.exported_at,
                      coverage=payload.coverage, records=payload.records)
    return stage_import(capture, user.username)


def import_error(exc):
    status = 409 if isinstance(exc, review.Conflict) else 404 if isinstance(exc, LookupError) else 422
    return HTTPException(status, str(exc))


def stage_import(payload, actor):
    try:
        with store.connect(write=True) as db:
            identifier = (review.stage_capture(db, payload, actor) if isinstance(payload, Capture)
                          else review.stage_bundle(db, payload, actor))
    except (ValueError, LookupError) as exc:
        raise import_error(exc) from exc
    return {"id": identifier, "applied": False}


@app.post("/api/v1/imports")
def upload_import(payload: Annotated[Capture | review.Bundle, Field(discriminator="format")], request: Request,
                  auth: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if auth:
        with store.connect() as db:
            token = db.execute("SELECT * FROM staging_tokens WHERE digest=?",
                               (store.digest(auth.credentials),)).fetchone()
        if token:
            if not isinstance(payload, Capture) or payload.source not in json.loads(token["sources"]):
                raise HTTPException(403, "Token cannot stage this source")
            return stage_import(payload, token["label"])
    user = identity(request, auth)
    admin(user, write_header(request))
    return stage_import(payload, user.username)


@app.get("/api/v1/imports")
def import_list(user: Identity = Depends(identity)):
    if user.role != "admin":
        raise HTTPException(403, "Admin access required")
    with store.connect() as db:
        return {"proposals": review.listing(db), "runs": [dict(row) for row in db.execute(
            "SELECT * FROM capture_runs ORDER BY id DESC LIMIT 100")]}


@app.post("/api/v1/imports/preview")
def import_preview(payload: ImportSelection, user: Identity = Depends(admin)):
    try:
        with store.connect() as db:
            ids = list(dict.fromkeys(payload.ids))
            preview = review.plan(db, ids)
            preview["proposals"] = [{
                **{field: row[field] for field in ("id", "source", "kind", "created_at")},
                "captured_at": json.loads(row["body"]).get("captured_at"),
                "coverage": json.loads(row["body"]).get("coverage"),
            } for identifier in ids if (row := review.proposal(db, identifier))]
            return preview
    except (ValueError, LookupError) as exc:
        raise import_error(exc) from exc


@app.post("/api/v1/imports/approve")
def import_approve(payload: ImportApproval, user: Identity = Depends(admin)):
    try:
        with store.connect(write=True) as db:
            identifier = review.approve(db, list(dict.fromkeys(payload.ids)), payload.revision,
                                        payload.removals, payload.replacements, user.username)
    except (ValueError, LookupError) as exc:
        raise import_error(exc) from exc
    return {"id": identifier}


@app.post("/api/v1/imports/{identifier}/dismiss")
def import_dismiss(identifier: str, user: Identity = Depends(admin)):
    try:
        with store.connect(write=True) as db:
            review.dismiss(db, identifier, user.username)
    except (ValueError, LookupError) as exc:
        raise import_error(exc) from exc
    return {"id": identifier}


@app.post("/api/v1/imports/{identifier}/undo")
def import_undo(identifier: str, user: Identity = Depends(admin)):
    try:
        with store.connect(write=True) as db:
            return {"id": review.undo(db, identifier, user.username)}
    except (ValueError, LookupError) as exc:
        raise import_error(exc) from exc


@app.post("/api/v1/inventory/export")
def inventory_export(payload: ExportSelection, user: Identity = Depends(admin)) -> review.Bundle:
    try:
        with store.connect() as db:
            return review.export(db, payload.ids)
    except ValueError as exc:
        raise import_error(exc) from exc


@app.get("/api/v1/push/capabilities", dependencies=[Depends(identity)])
async def push_capabilities():
    with store.connect() as db:
        return await push.get_capabilities(db)


@app.get("/api/v1/push/history")
def push_history(user: Identity = Depends(identity), limit: int = Query(50, ge=1, le=500)):
    if user.role != "admin":
        raise HTTPException(403, "Admin access required")
    with store.connect() as db:
        return push.list_history(db, limit=limit)


@app.get("/api/v1/push/opnsense/next-ip")
def push_opnsense_next_ip(network_id: str = Query(..., min_length=1, max_length=200), user: Identity = Depends(identity)):
    if user.role != "admin":
        raise HTTPException(403, "Admin access required")
    try:
        with store.connect() as db:
            return push.suggest_next_ip(db, network_id)
    except push.PushError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.post("/api/v1/push/opnsense/hosts/plan")
async def push_opnsense_host_plan(payload: push.OpnsenseHostPlanRequest, user: Identity = Depends(admin)):
    try:
        return await push.plan_opnsense_host(payload, user.username)
    except push.PushError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.post("/api/v1/push/switches/port-vlan/plan")
async def push_switch_port_vlan_plan(payload: push.SwitchPortVlanPlanRequest, user: Identity = Depends(admin)):
    try:
        return await push.plan_switch_port_vlan(payload, user.username)
    except push.PushError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.post("/api/v1/push/{plan_id}/apply")
async def push_apply(plan_id: str, payload: push.ApplyPlanRequest, user: Identity = Depends(admin)):
    try:
        return await push.apply_plan(plan_id, payload, user.username)
    except push.PushError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.post("/api/v1/push/{plan_id}/rollback-plan")
async def push_rollback_plan(plan_id: str, user: Identity = Depends(admin)):
    try:
        return await push.create_rollback_plan(plan_id, user.username)
    except push.PushError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@app.get("/api/v1/audit")
def audit_log(user: Identity = Depends(identity), offset: int = Query(0, ge=0)):
    if user.role != "admin":
        raise HTTPException(403, "Admin access required")
    with store.connect() as db:
        rows = [dict(row) for row in db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 100 OFFSET ?", (offset,))]
    for row in rows:
        for field in ("before", "after"):
            if row[field] is not None:
                row[field] = json.loads(row[field])
    return rows


dist = Path(os.environ.get("HOMENET_WEB_DIST", "web/dist"))
if (dist / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")


@app.get("/", include_in_schema=False)
def homepage():
    if (dist / "index.html").is_file():
        return FileResponse(dist / "index.html")
    raise HTTPException(404, "Web build is unavailable")
