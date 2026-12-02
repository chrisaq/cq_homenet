import argparse
import getpass
import json
import os
import secrets
import sqlite3
from pathlib import Path

from . import store


def main():
    parser = argparse.ArgumentParser(prog="homenet")
    sub = parser.add_subparsers(dest="command", required=True)
    user = sub.add_parser("user")
    user.add_argument("username")
    user.add_argument("--role", choices=("admin", "viewer"), default="viewer")
    for name in ("token", "revoke"):
        sub.add_parser(name).add_argument("label")
    staging = sub.add_parser("staging-token")
    staging.add_argument("label")
    staging.add_argument("sources", nargs="+")
    ingest = sub.add_parser("ingest")
    ingest.add_argument("path", type=Path)
    wiki = sub.add_parser("wiki")
    wiki.add_argument("path", type=Path)
    wiki.add_argument("--apply", action="store_true")
    wiki.add_argument("--actor", default=os.environ.get("USER", "operator"))
    sub.add_parser("backup").add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "ingest":
        from homenet_tools.models import Capture
        from . import review
        payload = json.loads(args.path.read_bytes())
        actor = os.environ.get("USER", "operator")
        with store.connect(write=True) as db:
            identifier = (review.stage_capture(db, Capture.model_validate(payload), actor)
                          if payload.get("format") == "homenet.capture"
                          else review.stage_bundle(db, review.Bundle.model_validate(payload), actor))
        print(json.dumps({"id": identifier}))
        return
    if args.command == "staging-token":
        from .review import OWNERS, owner
        if any(owner(source) not in OWNERS for source in args.sources):
            parser.error("Unknown capture source")
        token = secrets.token_urlsafe(32)
        with store.connect(write=True) as db:
            db.execute("INSERT INTO staging_tokens VALUES (?,?,?)",
                       (store.digest(token), args.label, json.dumps(args.sources)))
        print(token)
        return
    if args.command == "wiki":
        from .wiki import seed
        records = store.validate_records(seed(args.path))
        if not args.apply:
            print(json.dumps([item.model_dump() for item in records], indent=2))
        else:
            with store.connect(write=True) as db:
                changed = store.import_records(db, "wiki", records, args.actor,
                                               coverage="Reviewed Homelab wiki import")
            print(f"{'Imported' if changed else 'Already imported'} {len(records)} records")
        return
    if args.command == "backup":
        with store.connect() as db:
            descriptor = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            destination = sqlite3.connect(args.output)
            try:
                db.backup(destination)
                if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeError("Backup integrity check failed")
            finally:
                destination.close()
        return
    if args.command == "user":
        from pwdlib import PasswordHash
        password = getpass.getpass("Password: ")
        if len(password) < 12 or password != getpass.getpass("Repeat password: "):
            parser.error("Use matching passwords of at least 12 characters")
        encoded = PasswordHash.recommended().hash(password)
        with store.connect(write=True) as db:
            db.execute("""INSERT INTO users VALUES (?,?,?) ON CONFLICT(username)
                DO UPDATE SET role=excluded.role,password=excluded.password""",
                (args.username, args.role, encoded))
            db.execute("DELETE FROM sessions WHERE username=?", (args.username,))
        return
    with store.connect(write=True) as db:
        if args.command == "revoke":
            db.execute("DELETE FROM tokens WHERE label=?", (args.label,))
            db.execute("DELETE FROM staging_tokens WHERE label=?", (args.label,))
        else:
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO tokens VALUES (?,?,?)", (store.digest(token), args.label, store.now()))
    if args.command == "token":
        print(token)
