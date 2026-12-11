"""Internal switch configuration pusher service for Hasivo and HORACO switches."""

from __future__ import annotations

import asyncio
import os
import secrets
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from homenet_tools import hasivo, horaco
from homenet_tools.hasivo import HasivoAccessError, HasivoConflictError, HasivoWriteError

bearer = HTTPBearer(auto_error=False)
_locks: dict[str, asyncio.Lock] = {}

app = FastAPI(title="Homenet Switch Pusher", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None)


def _lock_for(device: str) -> asyncio.Lock:
    lock = _locks.get(device)
    if lock is None:
        lock = asyncio.Lock()
        _locks[device] = lock
    return lock


def _require_token(auth: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
    expected = os.environ.get("HOMENET_PUSHER_TOKEN", "")
    if not expected:
        raise HTTPException(503, "Pusher token not configured")
    if not auth or not secrets.compare_digest(auth.credentials, expected):
        raise HTTPException(401, "Invalid pusher bearer token")


def configured_switches() -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if os.environ.get("HOMENET_HASIVO_DRIVER"):
        try:
            driver = hasivo.load_switch_driver()
            inventory = driver.load_inventory()
            for name in ("hasivo-dc", "hasivo-cave"):
                cfg = inventory.get(name)
                if not cfg:
                    continue
                pw_env = cfg.get("password_env")
                has_creds = bool(os.environ.get("CQ_HASIVO_PASSWORD") or (pw_env and os.environ.get(pw_env)))
                if has_creds:
                    result.append({
                        "device": name,
                        "record_id": f"device:{name}",
                        "driver": "hasivo",
                        "dataset": f"hasivo:{name}:ports",
                        "supports_tagged_only": True,
                    })
        except (OSError, ValueError):
            pass
    if os.environ.get("HOMENET_HORACO_PASSWORD"):
        result.append({
            "device": "horaco",
            "record_id": "device:horaco",
            "driver": "horaco",
            "dataset": "horaco:ports",
            "supports_tagged_only": False,
        })
    return result


class PortVlanPushRequest(BaseModel):
    port: int = Field(ge=1, le=64)
    pvid: int | None = Field(default=None, ge=1, le=4094)
    untagged: list[int] = Field(default_factory=list, max_length=16)
    tagged: list[int] = Field(default_factory=list, max_length=128)
    dry_run: bool = False
    expected_fingerprint: str | None = None
    save: bool = True
    vlan_names: dict[int, str] = Field(default_factory=dict)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/switches", dependencies=[Depends(_require_token)])
def list_switches() -> dict[str, Any]:
    return {"switches": configured_switches()}


@app.get("/switches/{device}/state", dependencies=[Depends(_require_token)])
async def switch_state(device: str) -> dict[str, Any]:
    known = {item["device"]: item for item in configured_switches()}
    info = known.get(device)
    if not info:
        raise HTTPException(404, f"Switch {device} is not configured on pusher")
    async with _lock_for(device):
        try:
            if info["driver"] == "hasivo":
                return await asyncio.to_thread(hasivo.read_switch_state, device)
            return await asyncio.to_thread(horaco.read_switch_state)
        except HasivoAccessError as exc:
            raise HTTPException(503, str(exc)) from exc
        except (OSError, TimeoutError) as exc:
            raise HTTPException(502, f"Could not reach {device}: {type(exc).__name__}") from exc


@app.post("/switches/{device}/port-vlan", dependencies=[Depends(_require_token)])
async def push_port_vlan(device: str, body: PortVlanPushRequest) -> dict[str, Any]:
    known = {item["device"]: item for item in configured_switches()}
    info = known.get(device)
    if not info:
        raise HTTPException(404, f"Switch {device} is not configured on pusher")
    async with _lock_for(device):
        try:
            if info["driver"] == "hasivo":
                return await asyncio.to_thread(
                    hasivo.apply_port_vlan,
                    device,
                    body.port,
                    pvid=body.pvid,
                    untagged=body.untagged,
                    tagged=body.tagged,
                    dry_run=body.dry_run,
                    expected_fingerprint=body.expected_fingerprint,
                    save=body.save,
                    vlan_names=body.vlan_names,
                )
            return await asyncio.to_thread(
                horaco.apply_port_vlan,
                body.port,
                pvid=body.pvid,
                untagged=body.untagged,
                tagged=body.tagged,
                dry_run=body.dry_run,
                expected_fingerprint=body.expected_fingerprint,
                save=body.save,
            )
        except HasivoConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except HasivoAccessError as exc:
            raise HTTPException(503, str(exc)) from exc
        except HasivoWriteError as exc:
            raise HTTPException(502, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (OSError, TimeoutError) as exc:
            raise HTTPException(502, f"Switch communication failed for {device}: {type(exc).__name__}") from exc


def main() -> None:
    import uvicorn

    host = os.environ.get("HOMENET_PUSHER_HOST", "0.0.0.0")
    raw_port = os.environ.get("HOMENET_PUSHER_LISTEN_PORT", "8081")
    port = int(raw_port) if raw_port.isdigit() else 8081
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
