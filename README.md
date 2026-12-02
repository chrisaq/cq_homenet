# Homelab Network

Private network inventory and topology for the homelab. Svelte 5 serves the same versioned FastAPI data that agents and services consume. SQLite holds local inventory, audit events, and the latest collected datasets.

## Run locally

```sh
uv sync --locked
npm --prefix web ci
npm --prefix web run build
uv run alembic upgrade head
uv run homenet user operator --role admin
HOMENET_INSECURE_COOKIE=1 uv run uvicorn homenet.api:app --host 127.0.0.1 --port 8080
```

Open http://127.0.0.1:8080 for the UI. The API schema and interactive documentation are under `/api/v1/openapi.json` and `/api/v1/docs`. For frontend development, run `npm --prefix web run dev` and set `HOMENET_ORIGIN` on the API to the Vite origin.

## Seed and operate the inventory

Review the import, then apply it from the same app version and against the same database as the server.

```sh
uv run homenet wiki ~/Sync/Wiki/Homelab
uv run homenet wiki ~/Sync/Wiki/Homelab --apply --actor operator
```

The first apply transfers patch-panel records, jacks, cables, and locations into the local inventory. Wiki-derived switch port notes, addresses, and policy descriptions remain source-labeled reference data. A planned connection is excluded from cable tracing until it is documented as cabled. For a cable move, retire the old connection before marking the new cable as documented.

Run `homenet user NAME --role viewer` for a read-only browser account. Run `homenet token LABEL` to issue a service token, and `homenet revoke LABEL` to revoke it. The issue command prints the token once. Call the API with an `Authorization: Bearer …` header. Start with `GET /api/v1/overview` for a consistent snapshot or use `/inventory?kind=network`, `/topology`, `/sightings?unidentified=true`, and `/sources` for smaller reads.

## Connect the collectors

Use the environment keys in [the Secret template](deploy/collectors.secret.example). Omitting a source URL or host disables that collector.

| Source | Configuration and acceptance check |
|---|---|
| OPNsense | Use the router HTTPS origin and API key pair. Scope the account to the diagnostics, VLAN configuration, Dnsmasq, and filter and alias reads listed in `homenet/collect.py`. Verify interface addresses, VLAN IDs, DHCP ranges, and pagination against the installed version. |
| UniFi | Use the local Network application's HTTPS origin, integration API key, and a site UUID from `/integration/v1/sites`. Confirm AP and SSID coverage against the controller. A client without a reported AP ID remains visible without an attachment. |
| EdgeSwitch | Set the management address and a read-only SNMPv3 SHA/AES authPriv account. Confirm IF-MIB port names, Q-BRIDGE VLAN and forwarding tables, and LLDP coverage against the switch. |

Mount the internal CA and set `HOMENET_CA_FILE` when a collector uses an internal certificate. `HOMENET_OBSERVATION_INTERVAL` and `HOMENET_CONFIG_INTERVAL` default to 60 and 300 seconds. Source health indicates the most recent attempt and last successful collection. A failed fetch preserves the last successful dataset.

If the router keeps legacy rule groups outside the API, prepare a sanitized rule and alias inventory offline and stage it from the Firewall view for approval in the inbox. The import accepts the same rule fields as a regular API inventory record.

```json
{
  "exported_at": "2026-12-01T18:00:00+01:00",
  "coverage": "Legacy interface filter rules and their aliases from OPNsense",
  "records": [
    {
      "id": "rule:opnsense/legacy-7",
      "kind": "rule",
      "name": "Example rule",
      "refs": {},
      "data": {"interface": "LAN", "position": 7, "direction": "in", "action": "pass"}
    }
  ]
}
```

Only normalized inventory belongs in that import. The view represents rule configuration and collection coverage. Policy intent descriptions in the wiki import are available on the associated networks.

## k3s rollout and restore

1. Build and push the Docker image to the private homelab registry. Set the image digest in the Flux-managed deployment. Add the resources from [deploy](deploy/) to the cluster repo's Flux app tree alongside the SOPS-encrypted `homenet-collectors` Secret. Use the internal Traefik ingress and ensure the chosen hostname matches `HOMENET_ORIGIN`.
2. Reconcile and wait for readiness. Set up the first named admin using `kubectl -n homenet exec -it deploy/homenet -- homenet user operator --role admin`. To import the wiki, copy its three inventory Markdown files into a temporary directory with a `network/` subdirectory inside the pod and run the same preview and apply commands there.
3. Check collector coverage, trace the house-to-garage links, and confirm that a service token sees the same inventory as the UI. Inspect the current and planned garage AP links. Check the live router or load a dated fallback for legacy firewall coverage.
4. Make an online backup with `homenet backup /tmp/homenet-backup.sqlite3` and copy the completed file to the homelab backup store. The command checks SQLite integrity. Test against a separate app instance by setting `HOMENET_DB` to a copy of the backup. For a production restore, stop the app before restoring the database file with its original owner and permissions.
5. After backing up and validating the deployed app, link the wiki's network overview and inventory tables to the app. Keep the wiki's operational notes.

Use `uv run pytest`, `npm --prefix web run check`, `npm --prefix web run build`, and `kubectl kustomize deploy` for local verification.

## Staged imports and portable exports

Open **Imports & exports** as an admin. Structural collector changes, rule snapshots, and uploaded JSON files enter the inbox. Select related proposals together if they reference one another. Review the diff and explicitly select removals or replacements of bundle conflicts. Approvals are audited and can be reversed by staging an undo. Failed and partial reads appear in collection history and keep the last published inventory. Sightings and operational measurements refresh separately.

The web UI exports a component, a selection, or a full versioned inventory bundle. Upload the same JSON to stage a restore or merge. A full bundle retains source layers and observation history. Use the SQLite backup workflow for credentials, accounts, pending reviews, and audit history.

```sh
uv run cq_homenet_opnsense capture vlans > router-vlans.json
uv run homenet ingest router-vlans.json
uv run homenet staging-token edge-job edgeswitch:ports edgeswitch:fdb
uv run cq_homenet_edgeswitch capture ports --submit
uv run cq_homenet_export --format wiki
uv run cq_homenet_export --format wiki --wiki-root ~/Sync/Wiki/Homelab/Homelab --apply
```

Standalone scripts also run directly with `uv run --script tools/homenet_tools/opnsense.py --help`. Device commands support `capture`, `normalize` for saved versioned captures, and `export` reports. For API calls, set `HOMENET_API_URL` and `HOMENET_API_TOKEN` from the job's secret store. Use read tokens for reports and source-scoped staging tokens for submissions. `homenet revoke LABEL` revokes either token type.

The Hasivo command bridges to an explicit, trusted `cq_hasivo` installation through `HOMENET_HASIVO_DRIVER`. It uses the driver's configured credentials and read methods. Install the tooling package's `hasivo` extra or use the standalone Hasivo script, which declares that extra inline. The supported targets are `hasivo-dc` and `hasivo-cave`, each with separate `ports` and `fdb` captures. Commission these manually before putting the commands on a schedule.

For fixture replay, `normalize FILE --dataset NAME` uses the same adapter as collection with offline data. Each fixture has `captured_at`. OPNsense and UniFi fixtures carry `responses` keyed by API path, with a list of response objects for paginated paths. UniFi also needs `site`. EdgeSwitch and Hasivo fixtures carry the adapter's named `tables`, and Hasivo needs `device`.

### Kubernetes switch jobs

Build the application with Docker target `app`. Build target `importer` with a
named `switch_drivers` context containing the commissioned `cq_hasivo` source
and its AGPL-3.0-or-later license as `AGPL-3.0.txt`. The Dockerfile checks the
driver checksum. The templates under `deploy/hasivo` begin suspended for
one-off commissioning. The cluster runbook is
`../K3S-CLUSTER_SETUP/docs/services/homenet.md`.

`cq_homenet_horaco capture ports` and `capture fdb` read the firmware 7.3.3 management pages. Supply `HOMENET_HORACO_PASSWORD` through
the job's Secret and override `HOMENET_HORACO_USER` or `HOMENET_HORACO_HOST`
if needed. Its staging token scopes are `horaco:ports` and `horaco:fdb`.

### OPNsense read access

The `cq-homenet-acl` package in `deploy/opnsense` registers **Homenet:
Inventory reads** on OPNsense 26.7. Grant that privilege and **System: Deny
config write** to a dedicated API account. The package grants named read
routes and the query forms used for pagination.

The Homenet manifest maps `opnsense.internal` to the management IP and
mounts the existing public certificate with `HOMENET_OPNSENSE_CA_FILE`.
Keep the API key and secret in the encrypted `homenet-collectors` Secret.
The router certificate expires on 23 July 2027 UTC. Verify the replacement
fingerprint out of band and update the trust bundle before the collector
uses the renewed certificate.

`cq_homenet_opnsense capture legacy-firewall` reads the router's legacy rule
count and migration CSV. It validates the count and emits a dated
`snapshot:opnsense-firewall` capture for `homenet ingest` and admin review.

### Physical locations

Assign a device, host, panel, port, or jack to a location from its details drawer.
The overview and inventory API expose the assignment as `location_id` and as
`refs.location` when assigned. Administrators can set or clear it through
`PUT /api/v1/physical-location`. Device captures, wiki imports, and inventory
bundles cannot set or replace assignments. SQLite backups retain them.
