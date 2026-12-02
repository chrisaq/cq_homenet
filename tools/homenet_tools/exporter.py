#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["cq-homenet-tools"]
# [tool.uv.sources]
# cq-homenet-tools = { path = "..", editable = true }
# ///
import argparse
import csv
import io
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from homenet_tools.commands import api_call


def render(snapshot, format, heading="Network inventory"):
    records = sorted(snapshot["records"], key=lambda row: (row["kind"], row["name"], row["id"]))
    fields = ("id", "kind", "name", "dataset", "refs", "data")
    if format == "json":
        return json.dumps(snapshot, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if format == "csv":
        stream = io.StringIO()
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(fields)
        for row in records:
            values = [json.dumps(row[field], ensure_ascii=False, sort_keys=True)
                      if isinstance(row[field], dict) else str(row[field]) for field in fields]
            writer.writerow(["'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value
                             for value in values])
        return stream.getvalue()

    def cell(value):
        return (str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace("|", "&#124;").replace("\n", " ").replace("\r", " ").replace("`", "&#96;"))

    lines = [f"# {heading}", "", "Generated from Homenet. Edit inventory in the app.", "",
             "| Name | Type | Details | Source |", "| --- | --- | --- | --- |"]
    for row in records:
        data = row["data"]
        detail = "; ".join(f"{key.replace('_', ' ')} = {data[key]}" for key in (
            "cidr", "gateway", "reference_ip", "ip", "ips", "tag", "label", "status", "pvid", "tagged", "untagged",
        ) if data.get(key) is not None)
        refs = ", ".join(row["refs"].values())
        lines.append("| " + " | ".join(cell(value) for value in (
            row["name"], row["kind"], " · ".join(part for part in (detail, refs) if part), row["dataset"],
        )) + " |")
    sources = snapshot.get("sources", [])
    if sources:
        lines.extend(["", "## Source coverage", "", "| Dataset | Status | Published capture |",
                      "| --- | --- | --- |"])
        for source in sorted(sources, key=lambda item: item["id"]):
            lines.append("| " + " | ".join(cell(source.get(field) or "—") for field in
                                          ("id", "status", "collected_at")) + " |")
    return "\n".join(lines) + "\n"


def wiki_pages(snapshot):
    groups = {
        "networks.md": ("VLANs and networks", {"network", "vlan", "interface", "ssid", "pool"}),
        "devices.md": ("Devices and addresses", {"device", "host", "reservation", "dns"}),
        "patch-panel.md": ("Patch panels and ports", {"panel", "port", "jack", "cable", "location"}),
    }
    return {name: render({**snapshot, "records": [row for row in snapshot["records"] if row["kind"] in kinds]},
                         "markdown", heading) for name, (heading, kinds) in groups.items()}


def apply_wiki(root, pages):
    directory = root.resolve() / "network" / "generated"
    if directory.resolve() != directory:
        raise ValueError("Generated output cannot follow symlinks")
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in pages.items():
        target = directory / name
        if target.is_symlink():
            raise ValueError("Generated output cannot follow symlinks")
        if target.is_file() and target.read_text(encoding="utf-8") == content:
            continue
        with NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False) as output:
            output.write(content)
            os.fchmod(output.fileno(), 0o644)
        try:
            os.replace(output.name, target)
        finally:
            Path(output.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(prog="cq_homenet_export")
    parser.add_argument("--format", choices=("wiki", "json", "csv", "markdown"), default="json")
    parser.add_argument("--wiki-root", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.apply and (args.format != "wiki" or args.wiki_root is None):
        parser.error("--apply requires --format wiki and --wiki-root")
    snapshot = api_call("/api/v1/overview")
    if args.format != "wiki":
        print(render(snapshot, args.format), end="")
        return
    pages = wiki_pages(snapshot)
    if args.apply:
        apply_wiki(args.wiki_root, pages)
    else:
        for name, page in pages.items():
            print(f"--- network/generated/{name} ---\n{page}")


if __name__ == "__main__":
    main()
