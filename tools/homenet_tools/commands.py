import argparse
import asyncio
import json
import os
import ssl
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .models import Capture
from .device import PartialCapture, Unsupported

datasets = {
    "opnsense": {name: "observation" if name in {"arp", "ndp", "leases"} else "config"
                 for name in ("interfaces", "egress", "vlans", "pools", "hosts", "rules", "aliases", "arp", "ndp", "leases")},
    "unifi": {"devices": "config", "ssids": "config", "clients": "observation"},
    "edgeswitch": {"ports": "config", "neighbors": "config", "fdb": "observation"},
    "hasivo": {"ports": "config", "fdb": "observation"},
    "horaco": {"ports": "config", "fdb": "observation"},
}


async def fetcher(family, name, *, target=None, options=None):
    options = options or {}
    if family == "edgeswitch":
        from .edgeswitch import edgeswitch
        return await edgeswitch(os.environ["HOMENET_SNMP_HOST"], name)
    if family == "horaco":
        from .horaco import capture_device
        return await asyncio.to_thread(capture_device, name)
    if family == "hasivo":
        from .hasivo import capture_device
        return await asyncio.to_thread(capture_device, target, name)
    ca = os.environ.get("HOMENET_CA_FILE")
    if family == "opnsense":
        ca = os.environ.get("HOMENET_OPNSENSE_CA_FILE") or ca
    verify = ssl.create_default_context(cafile=ca) if ca else True
    if family == "opnsense":
        from .opnsense import opnsense
        async with httpx.AsyncClient(base_url=os.environ["HOMENET_OPNSENSE_URL"], verify=verify, timeout=10,
                trust_env=False, auth=(os.environ["HOMENET_OPNSENSE_KEY"], os.environ["HOMENET_OPNSENSE_SECRET"])) as client:
            return await opnsense(client, name, os.environ.get("HOMENET_ROUTER_NAME", "routelord"), **options)
    if family == "unifi":
        from .unifi import unifi
        async with httpx.AsyncClient(base_url=os.environ["HOMENET_UNIFI_URL"], verify=verify, timeout=10,
                trust_env=False, headers={"X-API-Key": os.environ["HOMENET_UNIFI_KEY"]}) as client:
            return await unifi(client, name, os.environ["HOMENET_UNIFI_SITE"], **options)
    raise ValueError("Unknown device family")


def api_call(path, *, body=None):
    ca = os.environ.get("HOMENET_API_CA_FILE") or os.environ.get("HOMENET_CA_FILE")
    verify = ssl.create_default_context(cafile=ca) if ca else True
    with httpx.Client(base_url=os.environ["HOMENET_API_URL"], verify=verify, timeout=30,
                      trust_env=False, headers={"Authorization": "Bearer " + os.environ["HOMENET_API_TOKEN"]}) as client:
        response = client.get(path) if body is None else client.post(path, json=body)
        response.raise_for_status()
        return response.json()


async def normalize_saved(family, name, capture):
    if family == "edgeswitch":
        from .edgeswitch import normalize_tables
        return normalize_tables(capture["tables"], name, capture.get("device", "edgeswitch1"))
    if family == "hasivo":
        from .hasivo import normalize_tables
        return normalize_tables(capture["device"], name, capture["tables"])
    if family == "horaco":
        from .horaco import normalize_tables
        return normalize_tables(name, capture["tables"])
    responses = capture["responses"]
    offsets = {}

    def response(request):
        if request.url.host != "saved.invalid":
            raise ValueError("Saved captures cannot make network requests")
        path = request.url.path
        value = responses[path]
        if isinstance(value, list):
            offset = offsets.get(path, 0)
            offsets[path] = offset + 1
            value = value[offset]
        return httpx.Response(200, json=value)

    async with httpx.AsyncClient(base_url="https://saved.invalid", transport=httpx.MockTransport(response)) as client:
        if family == "opnsense":
            from .opnsense import opnsense
            return await opnsense(client, name, capture.get("device", "routelord"))
        from .unifi import unifi
        return await unifi(client, name, capture["site"])


def main(family):
    parser = argparse.ArgumentParser(prog=f"cq_homenet_{family}")
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture")
    capture.add_argument("dataset", choices=[*datasets[family], *(["legacy-firewall"] if family == "opnsense" else [])])
    if family == "hasivo":
        capture.add_argument("device", choices=("hasivo-dc", "hasivo-cave"))
    capture.add_argument("--submit", action="store_true")
    normalize = commands.add_parser("normalize")
    normalize.add_argument("path", type=Path)
    normalize.add_argument("--dataset", choices=datasets[family], help="Normalize a saved vendor response fixture")
    normalize.add_argument("--submit", action="store_true")
    report = commands.add_parser("export")
    report.add_argument("--format", choices=("json", "csv", "markdown"), default="json")
    args = parser.parse_args()
    try:
        if args.command == "export":
            from .exporter import render
            snapshot = api_call("/api/v1/overview")
            snapshot["records"] = [row for row in snapshot["records"] if row["dataset"].startswith(family + ":")]
            print(render(snapshot, args.format), end="")
            return
        if args.command == "normalize":
            saved = json.loads(args.path.read_bytes())
            if args.dataset:
                result = asyncio.run(normalize_saved(family, args.dataset, saved))
                source = f"{family}:{saved['device']}:{args.dataset}" if family == "hasivo" else f"{family}:{args.dataset}"
                batch = Capture(source=source, captured_at=saved["captured_at"], records=result.records,
                                observations=result.observations, coverage=result.coverage)
            else:
                batch = Capture.model_validate(saved)
            if batch.source.split(":")[0] != family and not (family == "opnsense" and batch.source == "snapshot:opnsense-firewall"):
                raise ValueError("Capture belongs to a different device family")
        else:
            target = getattr(args, "device", None)
            source = ":".join(part for part in (family, target, args.dataset) if part)
            if family == "opnsense" and args.dataset == "legacy-firewall":
                source = "snapshot:opnsense-firewall"
            captured_at = datetime.now(UTC)
            try:
                result = asyncio.run(fetcher(family, args.dataset, target=target))
                batch = Capture(source=source, captured_at=captured_at, records=result.records,
                                observations=result.observations, coverage=result.coverage)
            except PartialCapture as exc:
                batch = Capture(source=source, captured_at=captured_at, status="partial", detail=str(exc)[:300])
            except Unsupported:
                batch = Capture(source=source, captured_at=captured_at, status="unsupported")
            except (httpx.HTTPError, OSError, ValueError, KeyError, ImportError, TimeoutError) as exc:
                detail = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
                print(f"Capture failed for {source}: {detail}", file=sys.stderr)
                batch = Capture(source=source, captured_at=captured_at, status="failed", detail=detail)
        if args.submit:
            print(json.dumps(api_call("/api/v1/imports", body=batch.model_dump(mode="json"))))
        else:
            print(batch.model_dump_json(indent=2))
        if batch.status != "complete":
            sys.exit(1)
    except httpx.HTTPStatusError as exc:
        parser.exit(1, f"API returned HTTP {exc.response.status_code}\n")
    except (ValueError, OSError, LookupError, Unsupported) as exc:
        reason = str(exc).splitlines()[0][:200] if str(exc) else ""
        suffix = f": {reason}" if reason else ""
        parser.exit(1, f"Command failed ({type(exc).__name__}{suffix})\n")
