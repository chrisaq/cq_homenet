import asyncio
import logging
import os
import sqlite3
from datetime import UTC, datetime

import httpx

from homenet_tools.commands import fetcher, datasets
from homenet_tools.device import Dataset, PartialCapture, Unsupported
from homenet_tools.models import Capture
from homenet_tools.opnsense import opnsense
from homenet_tools.unifi import unifi
from homenet_tools.edgeswitch import edgeswitch

from . import review, store

log = logging.getLogger(__name__)


def _stage_sync(capture, interval):
    with store.connect(write=True) as db:
        try:
            return review.stage_capture(db, capture, "scheduler", interval)
        except ValueError as exc:
            failed = capture.model_copy(update={"status": "failed", "records": [], "observations": [],
                                                "detail": type(exc).__name__})
            return review.stage_capture(db, failed, "scheduler", interval)


async def run_dataset(source, interval, fetch):
    captured_at = datetime.now(UTC)
    try:
        result = await fetch()
        capture = Capture(source=source, captured_at=captured_at,
                          records=store.validate_records(result.records),
                          observations=result.observations, coverage=result.coverage)
        review.validate_scope(source, capture.records, capture.observations)
    except PartialCapture as exc:
        capture = Capture(source=source, captured_at=captured_at, status="partial", detail=str(exc)[:300])
    except Unsupported as exc:
        capture = Capture(source=source, captured_at=captured_at, status="unsupported", detail=str(exc)[:300])
    except (httpx.HTTPError, ValueError, LookupError, TypeError, AttributeError, TimeoutError, OSError) as exc:
        detail = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        reason = str(exc).splitlines()[0][:200] if str(exc) else ""
        log.warning("Collection failed for %s (%s%s)", source, detail, f": {reason}" if reason else "")
        capture = Capture(source=source, captured_at=captured_at, status="failed", detail=detail)
    return await asyncio.to_thread(_stage_sync, capture, interval)


async def poll():
    intervals = {"config": int(os.environ.get("HOMENET_CONFIG_INTERVAL", "300")),
                 "observation": int(os.environ.get("HOMENET_OBSERVATION_INTERVAL", "60"))}
    families = {"opnsense": "HOMENET_OPNSENSE_URL", "unifi": "HOMENET_UNIFI_URL",
                "edgeswitch": "HOMENET_SNMP_HOST"}

    async def schedule(source, interval, fetch, delay):
        if delay > 0:
            await asyncio.sleep(delay)
        while True:
            try:
                await run_dataset(source, interval, fetch)
            except sqlite3.Error:
                log.exception("Could not persist %s", source)
            except Exception:
                log.exception("Unexpected collector error for %s", source)
            await asyncio.sleep(interval)

    pending = []
    for family, env in families.items():
        if not os.environ.get(env):
            continue
        for name, group in datasets[family].items():
            async def fetch(family=family, name=name):
                return await fetcher(family, name)
            pending.append((f"{family}:{name}", max(10, intervals[group]), fetch))

    async with asyncio.TaskGroup() as tasks:
        total = max(len(pending), 1)
        for index, (source, interval, fetch) in enumerate(pending):
            delay = (index * min(15.0, interval / 2)) / total
            tasks.create_task(schedule(source, interval, fetch, delay))
