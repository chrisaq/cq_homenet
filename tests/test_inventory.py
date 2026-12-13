import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from homenet import store
from homenet.api import app, passwords
from homenet.collect import Dataset, opnsense, run_dataset, unifi

HEADERS = {"X-Homenet-Write": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HOMENET_DB", str(tmp_path / "test.sqlite3"))
    command.upgrade(Config("alembic.ini"), "head")
    password = passwords.hash("local-testing-password")
    with store.connect(write=True) as db:
        db.executemany("INSERT INTO users VALUES (?,?,?)",
                       [("reader", "viewer", password), ("operator", "admin", password)])
        db.execute("INSERT INTO tokens VALUES (?,?,?)", (store.digest("test-token"), "test", store.now()))
    with TestClient(app, base_url="https://testserver") as http:
        yield http


def login(client, username="operator"):
    return client.post("/api/v1/session", headers=HEADERS,
                       json={"username": username, "password": "local-testing-password"})


def test_inventory_permissions_and_cable_trace(client):
    assert client.get("/api/v1/overview").status_code == 401
    assert login(client, "reader").status_code == 200
    panel = store.record("panel", "House panel")
    path = "/api/v1/inventory/" + panel.id
    assert client.put(path, headers=HEADERS, json=panel.model_dump()).status_code == 403
    token = {"Authorization": "Bearer test-token"}
    assert client.get("/api/v1/overview", headers=token).status_code == 200
    assert client.put(path, headers={**HEADERS, **token}, json=panel.model_dump()).status_code == 403
    assert login(client).status_code == 200
    assert client.put(path, json=panel.model_dump()).status_code == 403
    assert client.put(path, headers={**HEADERS, "Origin": "https://other.example"},
                      json=panel.model_dump()).status_code == 403
    front = store.record("port", "Front", refs={"panel": panel.id})
    rear = store.record("port", "Rear", refs={"panel": panel.id, "pass_through": front.id})
    jack = store.record("jack", "Office")
    cable = store.record("cable", "Run", refs={"a": rear.id, "b": jack.id})
    for item in (panel, front, rear, jack, cable):
        response = client.put("/api/v1/inventory/" + item.id, headers=HEADERS, json=item.model_dump())
        assert response.status_code == 200, response.text
    snapshot = client.get("/api/v1/overview").json()
    assert any(edge["relation"] == "pass_through" for edge in snapshot["topology"]["edges"])
    assert any(edge["source"] == rear.id and edge["target"] == jack.id for edge in snapshot["topology"]["edges"])
    assert client.delete("/api/v1/inventory/" + rear.id, headers=HEADERS).status_code == 409
    assert client.get("/api/v1/audit").json()[0]["actor"] == "operator"


def test_failed_collection_retains_snapshot_and_ip_reuse_stays_distinct(client):
    assert login(client).status_code == 200

    async def exercise():
        async def vlan():
            return Dataset([store.record("vlan", "Main", "15")])

        async def observe():
            return Dataset(observations=[
                store.Observation(mac="02:00:00:00:00:01", ip="192.0.2.8", method="arp"),
                store.Observation(mac="02:00:00:00:00:02", ip="192.0.2.8", method="arp"),
            ])

        async def fail():
            raise TimeoutError()

        identifier = await run_dataset("opnsense:vlans", 60, vlan)
        apply(client, [identifier])
        await run_dataset("opnsense:arp", 60, observe)
        await run_dataset("opnsense:arp", 60, observe)
        await run_dataset("opnsense:vlans", 60, fail)

    asyncio.run(exercise())
    first = client.get("/api/v1/overview").json()
    source = next(item for item in first["sources"] if item["id"] == "opnsense:vlans")
    assert source["status"] == "error" and source["collected_at"]
    assert first["records"][0]["id"] == "vlan:15"
    assert len(first["sightings"]) == 2
    assert all(len(row["evidence"]) == 1 for row in first["sightings"])
    target = first["sightings"][0]
    response = client.post("/api/v1/sightings/" + target["id"] + "/identify",
                           headers=HEADERS, json={"name": "Printer"})
    assert response.status_code == 200
    assert len(client.get("/api/v1/sightings?unidentified=true").json()) == 1


def test_import_preserves_local_edits_and_keeps_datasets_independent(client):
    panel = store.record("panel", "Panel")
    vlan = store.record("vlan", "Main", "15")
    with store.connect(write=True) as db:
        assert store.import_records(db, "wiki", [panel, vlan], "seed")
        rule = store.record("rule", "Default", "opnsense/default")
        assert store.import_records(db, "snapshot:opnsense-firewall", [rule], "seed")
        assert not store.import_records(db, "wiki", [panel, vlan], "seed")
    assert login(client).status_code == 200
    assert client.delete("/api/v1/inventory/" + panel.id, headers=HEADERS).status_code == 200
    with store.connect(write=True) as db:
        assert store.import_records(db, "wiki", [panel, store.record("vlan", "New label", "15")], "seed")
        assert not any(row.id == panel.id for row in store.entries(db))


def test_documented_vendor_response_shapes(client):
    payloads = {
        "/api/diagnostics/interface/get_interface_config": {
            "ix0": {"macaddr": "02:00:00:00:00:a1", "ipv4": [{"ipaddr": "192.0.2.1", "subnetbits": 24}]},
            "vlan015": {"ipv4": [{"ipaddr": "198.51.100.1", "subnetbits": 24}]},
        },
        "/api/dnsmasq/leases/search": {"total": 1, "rows": [
            {"address": "198.51.100.99", "hwaddr": "02:00:00:00:00:31", "expire": "1970-01-01"}]},
        "/integration/v1/sites/site/wifi/broadcasts": {"totalCount": 1, "data": [
            {"name": "Example WiFi", "id": "broadcast", "network": {"networkId": "main"}}]},
        "/integration/v1/sites/site/networks": {"totalCount": 1, "data": [{"id": "main", "vlanId": 15}]},
    }

    async def exercise():
        async with httpx.AsyncClient(base_url="https://vendor.example", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=payloads[request.url.path])
        )) as upstream:
            interfaces = await opnsense(upstream, "interfaces", "router")
            assert next(row for row in interfaces.records if row.id == "network:198.51.100.0/24").refs["vlan"] == "vlan:15"
            leases = await opnsense(upstream, "leases", "router")
            assert leases.observations[0].ip == "198.51.100.99"
            ssids = await unifi(upstream, "ssids", "site")
            assert ssids.records[0].refs["vlan"] == "vlan:15"

    asyncio.run(exercise())



def preview(client, ids):
    response = client.post("/api/v1/imports/preview", headers=HEADERS, json={"ids": ids})
    assert response.status_code == 200, response.text
    return response.json()


def apply(client, ids, **kwargs):
    response = client.post("/api/v1/imports/approve", headers=HEADERS,
                           json={"ids": ids, "revision": preview(client, ids)["revision"], **kwargs})
    assert response.status_code == 200, response.text


def stage(client, body):
    response = client.post("/api/v1/imports", headers=HEADERS, json=body)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def capture(source, *records, ago=0, status="complete"):
    return {"format": "homenet.capture", "source": source, "status": status,
            "captured_at": (datetime.now(UTC) - timedelta(seconds=ago)).isoformat(),
            "records": [record.model_dump() for record in records]}


def test_inbox_coalesces_and_preserves_inventory_on_partial_or_empty(client):
    assert login(client).status_code == 200
    switch = store.record("device", "EdgeSwitch", "edgeswitch1")
    port = store.record("port", "1", "edgeswitch1/1", refs={"device": switch.id})
    source = "edgeswitch:ports"
    identifier = stage(client, capture(source, switch, port))
    assert stage(client, capture(source, port, switch)) == identifier
    assert client.get("/api/v1/inventory").json() == []
    apply(client, [identifier])
    assert stage(client, capture(source, switch, status="partial")) is None
    assert stage(client, capture(source, ago=60)) is None
    empty = stage(client, capture(source))
    patch = preview(client, [empty])
    assert len(patch["changes"]) == 2
    apply(client, [empty])
    assert len(client.get("/api/v1/inventory").json()) == 2


def test_approval_rechecks_concurrent_changes_and_undo_detects_overlap(client):
    assert login(client).status_code == 200
    source = "opnsense:vlans"
    vlan = store.record("vlan", "Original", "15")
    first = stage(client, capture(source, vlan))
    apply(client, [first])
    second = stage(client, capture(source, store.record("vlan", "Later", "15")))
    reversal = client.post(f"/api/v1/imports/{first}/undo", headers=HEADERS).json()["id"]
    diff = preview(client, [reversal])
    apply(client, [second])
    response = client.post("/api/v1/imports/approve", headers=HEADERS,
                           json={"ids": [reversal], "revision": diff["revision"]})
    assert response.status_code == 409
    assert preview(client, [reversal])["conflicts"]


def test_undo_and_cross_proposal_references(client):
    assert login(client).status_code == 200
    port = store.record("port", "ix0", "routelord/ix0")
    ti = stage(client, capture("opnsense:interfaces", port))
    vlan = store.record("vlan", "Main", "15", refs={"parent": port.id})
    tv = stage(client, capture("opnsense:vlans", vlan))
    assert preview(client, [tv])["missing_references"]
    assert not preview(client, [ti, tv])["missing_references"]
    apply(client, [ti, tv])
    reverse = client.post(f"/api/v1/imports/{ti}/undo", headers=HEADERS).json()["id"]
    import json
    patch = preview(client, [reverse])
    removals = [json.dumps([row["table"], row["key"]], separators=(",", ":"))
                for row in patch["changes"] if row["after"] is None]
    apply(client, [reverse], removals=removals)
    assert client.get("/api/v1/inventory").json() == []


def test_bundle_preserves_layers_and_selects_cable_dependencies(client):
    assert login(client).status_code == 200
    panel = store.record("panel", "Panel")
    port = store.record("port", "Front", refs={"panel": panel.id})
    jack = store.record("jack", "Room")
    cable = store.record("cable", "Cable", refs={"a": port.id, "b": jack.id})
    with store.connect(write=True) as db:
        for item in (panel, port, jack, cable):
            store.insert(db, "local", item, store.now())
        store.insert(db, "local", store.record("vlan", "Local label", "15"), store.now())
        store.insert(db, "opnsense:vlans", store.record("vlan", "Upstream", "15"), store.now())
    result = client.post("/api/v1/inventory/export", headers=HEADERS, json={"ids": [panel.id]})
    assert {row["id"] for row in result.json()["records"]} == {panel.id, port.id, cable.id, jack.id}
    bundle = client.post("/api/v1/inventory/export", headers=HEADERS, json={}).json()
    assert len(bundle["records"]) == 6
    with store.connect(write=True) as db:
        db.execute("DELETE FROM records")
    identifier = stage(client, bundle)
    apply(client, [identifier])
    assert client.post("/api/v1/inventory/export", headers=HEADERS, json={}).json() == bundle
    assert stage(client, bundle) == identifier


def test_staging_token_permissions(client):
    with store.connect(write=True) as db:
        db.execute("INSERT INTO staging_tokens VALUES (?,?,?)",
                   (store.digest("stage-only"), "collector", '["opnsense:vlans"]'))
    auth = {"Authorization": "Bearer stage-only"}
    vlan = store.record("vlan", "Main", "15")
    allowed = client.post("/api/v1/imports", headers=auth, json=capture("opnsense:vlans", vlan))
    assert allowed.status_code == 200, allowed.text
    denied = client.post("/api/v1/imports", headers=auth, json=capture("opnsense:rules", vlan))
    assert denied.status_code == 403
    assert client.get("/api/v1/overview", headers=auth).status_code == 401
    assert client.post("/api/v1/imports/approve", headers=auth,
                       json={"ids": [allowed.json()["id"]], "revision": "x"}).status_code == 401


def test_wiki_export_keeps_authored_pages(tmp_path):
    from homenet_tools.exporter import apply_wiki, wiki_pages

    network = tmp_path / "network"
    network.mkdir()
    existing = network / "index.md"
    existing.write_text("# Authored notes\n")
    snapshot = {"records": [], "sources": []}
    pages = wiki_pages(snapshot)
    apply_wiki(tmp_path, pages)
    generated = network / "generated" / "networks.md"
    before = generated.stat().st_mtime_ns
    apply_wiki(tmp_path, wiki_pages(snapshot))
    assert generated.read_text() == pages["networks.md"]
    assert generated.stat().st_mtime_ns == before
    assert existing.read_text() == "# Authored notes\n"


def test_hasivo_bridge_reads_only_structured_driver_methods(tmp_path, monkeypatch):
    from homenet_tools.hasivo import capture_device

    driver = tmp_path / "driver"
    driver.write_text("""
def load_inventory():
    return {"hasivo-dc": {"host": "example.invalid"}}
def credentials(config):
    return ("tester", "fixture")
class HasivoSwitch:
    nports = 1
    def __init__(self, name, host, user, password, dry_run):
        assert dry_run
        self.s = self
    def close(self): pass
    def fetch_ports(self):
        return {1: {"link": "Link Up", "speed": "10G", "pvid": 1}}
    def fetch_vlans(self):
        return {1: {"tagged": set(), "untagged": {1}}, 15: {"tagged": {1}, "untagged": set()}}
    def fetch_mac_table(self):
        return {"macs": [{"mac": "02:00:00:00:00:01", "vlan": 15, "port": "1"}]}
""")
    monkeypatch.setenv("HOMENET_HASIVO_DRIVER", str(driver))
    port = capture_device("hasivo-dc", "ports").records[1]
    assert port.id == "port:hasivo-dc/1"
    assert port.data["tagged"] == [15] and port.data["speed_mbps"] == 10000
    assert capture_device("hasivo-dc", "fdb").observations[0].attachment == port.id

    flaky = tmp_path / "flaky_driver"
    flaky.write_text("""
calls = 0
def load_inventory():
    return {"hasivo-cave": {"host": "example.invalid"}}
def credentials(config):
    return ("tester", "fixture")
class HasivoSwitch:
    nports = 1
    def __init__(self, name, host, user, password, dry_run):
        self.s = self
    def close(self): pass
    def fetch_ports(self):
        global calls
        calls += 1
        if calls == 1:
            raise TimeoutError("cold connect timeout")
        return {1: {"link": "Link Up", "speed": "2500M", "pvid": 1}}
    def fetch_vlans(self):
        return {1: {"tagged": set(), "untagged": {1}}}
""")
    monkeypatch.setenv("HOMENET_HASIVO_DRIVER", str(flaky))
    retried = capture_device("hasivo-cave", "ports", attempts=2, retry_delay=0)
    assert retried.records[1].id == "port:hasivo-cave/1"


def test_native_fixture_replay_uses_live_normalizer_and_rejects_partial_pages():
    from homenet_tools.commands import normalize_saved
    from homenet_tools.device import PartialCapture

    path = "/api/interfaces/vlan_settings/search_item"
    response = {"rows": [{"tag": 15, "descr": "Main", "if": "ix0"}], "total": 1}

    async def replay():
        result = await normalize_saved("opnsense", "vlans", {"responses": {path: response}})
        assert result.records[0].id == "vlan:15"
        incomplete = {**response, "total": 2}
        with pytest.raises(PartialCapture):
            await normalize_saved("opnsense", "vlans", {"responses": {path: [
                incomplete, {"rows": [], "total": 2},
            ]}})

    asyncio.run(replay())


def test_horaco_adapter_keeps_documented_port_ids_and_rejects_incomplete_tables():
    from homenet import review
    from homenet_tools.device import PartialCapture
    from homenet_tools.horaco import normalize_tables

    ports = {number: {"pvid": 1, "state": "Enable", "link": "Link Up", "speed": "2500M"}
             for number in range(1, 11)}
    tables = {"ports": ports, "vlans": {1: {"tagged": [], "untagged": list(ports)}}}
    capture = normalize_tables("ports", tables)
    assert len(capture.records) == 11
    assert capture.records[-1].id == "port:horaco/10"
    review.validate_scope("horaco:ports", capture.records, [])
    ports[10] = {}
    with pytest.raises(PartialCapture):
        normalize_tables("ports", tables)


def test_horaco_firmware_html_parses_membership_and_checks_fdb_count():
    from homenet_tools.device import PartialCapture
    from homenet_tools.horaco import mac_rows, port_tables

    ports = "<tr><td></td><td>8</td><td>&nbsp;</td><td>2.5G/FULL</td><td>AUTO/AUTO</td><td>Enable</td><td>Disable</td><td>1522</td><td>---</td></tr>"
    vlan = "<tr><td>15</td><td>main</td><td>S</td><td>[U] : 4 [T] : 1,8</td><td>Delete</td></tr>"
    tables = port_tables(ports, vlan)
    assert tables["ports"][8]["speed"] == "2.5G"
    assert tables["vlans"][15] == {"untagged": {4}, "tagged": {1, 8}}
    entry = "1&nbsp;15&nbsp;ge1/8&nbsp;0200-0000-0001&nbsp;1&nbsp;0<br>\n"
    assert mac_rows(entry + "Total&nbsp;of&nbsp;Entry&nbsp;1")["macs"][0]["port"] == "8"
    with pytest.raises(PartialCapture):
        mac_rows(entry + "Total&nbsp;of&nbsp;Entry&nbsp;2")


def test_opnsense_exact_acl_and_legacy_csv():
    from pathlib import Path
    from xml.etree import ElementTree
    from homenet_tools.device import PartialCapture
    from homenet_tools.opnsense import legacy_firewall

    acl = ElementTree.parse(Path("deploy/opnsense/ACL.xml"))
    read_block = acl.find("page-cq-homenet-read")
    assert read_block is not None
    paths = [element.text for element in read_block.iter("pattern")]
    egress_paths = {
        "api/diagnostics/interface/get_routes",
        "api/routing/settings/search_gateway",
        "api/routing/settings/search_gateway?current=*&rowCount=*",
        "api/firewall/source_nat/get",
        "api/firewall/source_nat/search_rule",
        "api/firewall/source_nat/search_rule?current=*&rowCount=*",
        "api/firewall/migration/count_outbound",
        "api/firewall/migration/download_outbound",
    }
    assert egress_paths <= set(paths)
    assert len(paths) == len(set(paths))
    previous_paths = set(paths) - egress_paths
    assert len(previous_paths) == 20
    assert all(path.startswith("api/") and "*" not in path.removesuffix("?current=*&rowCount=*") for path in paths)
    assert sum(path.endswith("?current=*&rowCount=*") for path in previous_paths) == 8
    write_block = acl.find("page-cq-homenet-dnsmasq-write")
    assert write_block is not None
    write_paths = [element.text for element in write_block.iter("pattern")]
    assert set(write_paths) == {
        "api/dnsmasq/settings/get_host/*",
        "api/dnsmasq/settings/add_host",
        "api/dnsmasq/settings/set_host/*",
        "api/dnsmasq/settings/del_host/*",
        "api/dnsmasq/service/reconfigure",
    }
    text = "@uuid,action,interface,direction,source_net,destination_net,description\na,pass,lan,in,any,any,One\n"
    result = legacy_firewall(text, 1)
    assert result.records[0].id == "rule:opnsense/legacy/a"
    assert result.records[0].data["direction"] == "in"
    with pytest.raises(PartialCapture):
        legacy_firewall(text, 2)


def test_opnsense_26_7_normalizes_loopback_and_alias_fields():
    from homenet_tools.opnsense import firewall_rows, interfaces, legacy_firewall

    result = interfaces({
        "lo0": {"ipv6": [{"ipaddr": "::1", "subnetbits": 128}]},
        "enc0": {"is_physical": False, "macaddr": "00:00:00:00:00:00"},
        "ix0": {"is_physical": True, "macaddr": "02:00:00:00:00:01"},
    }, "routelord")
    assert all(item.kind != "network" for item in result.records)
    assert {item.id for item in result.records if item.kind == "port"} == {"port:routelord/ix0"}
    store.validate_records(result.records)
    aliases = firewall_rows([{"uuid": "one", "name": "example", "type": "host",
                              "content": "192.0.2.1", "username": "fixture", "password": "fixture"}], alias=True)
    assert aliases.records[0].name == "example"
    assert "username" not in aliases.records[0].data
    assert "password" not in aliases.records[0].data
    semicolon = "@uuid;action;interface;direction;source_net;destination_net\na;pass;lan;in;any;any\n"
    assert legacy_firewall(semicolon, 1).records[0].data["action"] == "pass"


def test_opnsense_hybrid_egress_and_unresolved_policy():
    from homenet_tools.opnsense import internet_egress, legacy_source_nat

    gateway = {"interface": "wan", "if": "igc0"}
    routes = [{"destination": "default", "proto": "ipv4", "netif": "igc0", "gateway": "192.0.2.1"}]
    config = {"igc0": {"ipv4": [{"ipaddr": "192.0.2.2"}]}}
    legacy = legacy_source_nat(
        "@uuid;enabled;interface;ipprotocol;target;nonat\n;1;wan;inet;;0\n", 1)
    extra = {"enabled": True, "ipprotocol": "inet", "interface": "wan", "target": "192.0.2.3"}

    def capture(mode, rules):
        settings = {"filter": {"general": {"snat_mode": {mode: {"selected": 1}}}}}
        return internet_egress(routes, config, [gateway], settings, rules, "routelord").records[0]

    assert capture("automatic", legacy).data["nat_addresses"] == ["192.0.2.2"]
    assert capture("hybrid", legacy + [extra]).data["nat_status"] == "multiple"
    assert capture("advanced", [{**extra, "target": "unresolved_alias"}]).data["nat_status"] == "unresolved"
    assert capture("disabled", legacy).data["nat_status"] == "disabled"


def test_edgeswitch_capture_requires_all_physical_ports():
    from homenet_tools.device import PartialCapture
    from homenet_tools.edgeswitch import normalize_tables

    data = {name: {} for name in ("names", "admin", "oper", "speed", "bridge", "pvid", "egress", "untagged")}
    data["names"] = {str(number): f"0/{number}" for number in range(1, 27)} | {"99": "CPU Interface: 5/1"}
    records = normalize_tables(data, "ports", "edgeswitch1").records
    assert len(records) == 27
    assert records[-1].id == "port:edgeswitch1/26"
    del data["names"]["10"]
    with pytest.raises(PartialCapture):
        normalize_tables(data, "ports", "edgeswitch1")


def test_manual_location_survives_collectors_and_bundle_replacement(client):
    assert login(client).status_code == 200
    switch = store.record("device", "edgeswitch1", refs={"location": "location:garage"})
    house = store.record("location", "House")
    garage = store.record("location", "Garage")
    with store.connect(write=True) as db:
        for location in (house, garage):
            store.insert(db, "local", location, store.now())
        store.import_records(db, "wiki", [switch], "wiki")
    details = "/api/v1/inventory/" + switch.id
    assert client.get(details).json()["location_id"] is None

    path = "/api/v1/physical-location"
    assignment = {"record_id": switch.id, "location_id": house.id}
    assert client.put(path, headers=HEADERS, json=assignment).status_code == 200
    identifier = stage(client, capture("edgeswitch:ports", switch))
    apply(client, [identifier])
    assert client.get(details).json()["refs"]["location"] == house.id

    imported = switch.model_dump() | {"dataset": "local", "updated_at": store.now()}
    bundle = {"format": "homenet.inventory", "records": [imported]}
    response = client.post("/api/v1/imports", headers=HEADERS, json=bundle)
    assert response.status_code == 200
    apply(client, [response.json()["id"]])
    assert client.get(details).json()["location_id"] == house.id
    assert client.delete("/api/v1/inventory/" + house.id, headers=HEADERS).status_code == 409
    assert client.get("/api/v1/audit").status_code == 200

    assert login(client, "reader").status_code == 200
    assert client.put(path, headers=HEADERS, json=assignment).status_code == 403
    assert login(client).status_code == 200
    assert client.put(path, headers=HEADERS, json=assignment | {"location_id": None}).status_code == 200
    assert client.get(details).json()["location_id"] is None


def test_fdb_snapshot_supersedes_disappeared_attachment(client):
    from homenet_tools.models import Capture, Observation
    from homenet import review

    now = datetime.now(UTC)
    mac = "02:00:00:00:00:03"
    with store.connect(write=True) as db:
        host = store.record("host", "Fixture host", macs=[mac])
        store.insert(db, "local", host, store.now())
        for seconds, port in [(10, 3), (1, 5)]:
            observation = Observation(mac=mac, method="fdb", attachment=f"port:edgeswitch1/{port}")
            review.stage_capture(db, Capture(source="edgeswitch:fdb",
                captured_at=now - timedelta(seconds=seconds), observations=[observation]), "test", 60)
        (group,) = store.host_sightings(db, store.entries(db))
    assert group["host_id"] == host.id
    assert [(row["attachment"], row["active"]) for row in group["evidence"]] == [
        ("port:edgeswitch1/5", True), ("port:edgeswitch1/3", False),
    ]


def test_retired_cable_frees_endpoint_for_new_cable(client):
    assert login(client).status_code == 200
    port = store.record("port", "1", "edgeswitch1/1")
    jack_a = store.record("jack", "Room A")
    jack_b = store.record("jack", "Room B")
    old_cable = store.record("cable", "Old run", refs={"a": port.id, "b": jack_a.id}, status="documented")
    for item in (port, jack_a, jack_b, old_cable):
        assert client.put("/api/v1/inventory/" + item.id, headers=HEADERS, json=item.model_dump()).status_code == 200
    new_cable = store.record("cable", "New run", refs={"a": port.id, "b": jack_b.id}, status="documented")
    assert client.put("/api/v1/inventory/" + new_cable.id, headers=HEADERS, json=new_cable.model_dump()).status_code == 409
    retired = old_cable.model_copy(update={"data": {**old_cable.data, "retired": True}})
    assert client.put("/api/v1/inventory/" + retired.id, headers=HEADERS, json=retired.model_dump()).status_code == 200
    assert client.put("/api/v1/inventory/" + new_cable.id, headers=HEADERS, json=new_cable.model_dump()).status_code == 200


def test_identify_uses_minimal_overlay_and_supports_unlink(client):
    from homenet_tools.models import Capture, Observation
    from homenet import review

    assert login(client).status_code == 200
    house = store.record("location", "House")
    assert client.put("/api/v1/inventory/" + house.id, headers=HEADERS, json=house.model_dump()).status_code == 200
    host = store.record("host", "Nas", "nas", macs=["02:00:00:00:00:10"])
    identifier = stage(client, capture("opnsense:hosts", host))
    apply(client, [identifier])
    assert client.put("/api/v1/physical-location", headers=HEADERS,
                      json={"record_id": host.id, "location_id": house.id}).status_code == 200
    with store.connect(write=True) as db:
        review.stage_capture(db, Capture(
            source="opnsense:arp", captured_at=datetime.now(UTC),
            observations=[Observation(mac="02:00:00:00:00:11", ip="192.0.2.50", method="arp")],
        ), "test", 60)
    unidentified = client.get("/api/v1/sightings?unidentified=true").json()
    assert len(unidentified) == 1
    response = client.post(f"/api/v1/sightings/{unidentified[0]['id']}/identify",
                           headers=HEADERS, json={"host_id": host.id})
    assert response.status_code == 200
    with store.connect() as db:
        local_row = db.execute("SELECT payload FROM records WHERE dataset='local' AND id=?", (host.id,)).fetchone()
        local_item = store.raw_record(local_row)
        assert "location" not in local_item.refs
        assert local_item.data["identified_macs"] == ["02:00:00:00:00:11"]
    # Collector update to the host is NOT shadowed by the local overlay.
    updated_host = store.record("host", "Nas", "nas", macs=["02:00:00:00:00:10", "02:00:00:00:00:12"])
    apply(client, [stage(client, capture("opnsense:hosts", updated_host))])
    fetched = client.get("/api/v1/inventory/" + host.id).json()
    assert fetched["dataset"] == "opnsense:hosts"
    assert "02:00:00:00:00:12" in fetched["data"]["macs"]
    assert fetched["data"]["identified_macs"] == ["02:00:00:00:00:11"]
    # Unlink the identified MAC cleanly.
    unlink = client.delete(f"/api/v1/inventory/{host.id}/identified-mac/02:00:00:00:00:11", headers=HEADERS)
    assert unlink.status_code == 200
    assert "identified_macs" not in client.get("/api/v1/inventory/" + host.id).json()["data"]


def test_location_export_includes_physical_assignments_and_skips_expired_leases(client):
    assert login(client).status_code == 200
    house = store.record("location", "House")
    device = store.record("device", "Switch", "sw1")
    for item in (house, device):
        assert client.put("/api/v1/inventory/" + item.id, headers=HEADERS, json=item.model_dump()).status_code == 200
    assert client.put("/api/v1/physical-location", headers=HEADERS,
                      json={"record_id": device.id, "location_id": house.id}).status_code == 200
    with store.connect(write=True) as db:
        expired = store.record("lease", "Old", "192.0.2.77", ip="192.0.2.77", expires="2020-01-01T00:00:00+00:00")
        store.insert(db, "opnsense:leases", expired, store.now())
    exported = client.post("/api/v1/inventory/export", headers=HEADERS, json={"ids": [house.id]}).json()
    assert {row["id"] for row in exported["records"]} == {house.id, device.id}
    full = client.post("/api/v1/inventory/export", headers=HEADERS, json={}).json()
    assert all(row["kind"] != "lease" for row in full["records"])


def test_preview_reports_removal_warnings_and_replaceable_conflicts(client):
    import json

    assert login(client).status_code == 200
    port = store.record("port", "ix0", "routelord/ix0")
    vlan = store.record("vlan", "Main", "15", refs={"parent": port.id})
    apply(client, [stage(client, capture("opnsense:interfaces", port)), stage(client, capture("opnsense:vlans", vlan))])
    # Removing the port warns that vlan:15 depends on it.
    remove_port = stage(client, capture("opnsense:interfaces"))
    diff = preview(client, [remove_port])
    removal_key = json.dumps(["records", ["opnsense:interfaces", port.id]], separators=(",", ":"))
    assert removal_key in diff["removal_warnings"]
    assert [vlan.id, port.id] in diff["removal_warnings"][removal_key]
    # Bundle conflict on existing record appears in replaceable_conflicts, not blocking conflicts.
    bundle = {
        "format": "homenet.inventory",
        "records": [store.record("vlan", "Changed", "15", refs={"parent": port.id}).model_dump()
                    | {"dataset": "opnsense:vlans", "updated_at": store.now()}],
    }
    bid = stage(client, bundle)
    bdiff = preview(client, [bid])
    assert bdiff["conflicts"] == []
    assert len(bdiff["replaceable_conflicts"]) == 1


def test_key_and_record_sanitize_edge_cases():
    from homenet_tools.models import key, record

    assert key(".hidden") == "hidden"
    assert key("---///...") == "unknown"
    long_id = key("a" * 250)
    assert len(long_id) <= 191
    long_rec = record("rule", "x" * 300, "opnsense/long")
    assert len(long_rec.name) == 250


def test_nightly_source_staleness_and_sighting_pruning(client, monkeypatch):
    from homenet_tools.models import Capture, Observation
    from homenet import review

    assert login(client).status_code == 200
    monkeypatch.setenv("HOMENET_NIGHTLY_INTERVAL", "3600")
    old = datetime.now(UTC) - timedelta(hours=5)
    with store.connect(write=True) as db:
        review.stage_capture(db, Capture(source="horaco:fdb", captured_at=old, observations=[]), "job")
        # Insert an ancient sighting and verify pruning on next capture.
        ancient = (datetime.now(UTC) - timedelta(days=120)).isoformat(timespec="seconds")
        db.execute("INSERT INTO sightings VALUES (?,?,?,?,?,?)",
                   ("old-sighting", "homelab", "02:00:00:00:00:99", ancient, ancient,
                    '{"scope":"homelab","mac":"02:00:00:00:00:99","method":"arp","dataset":"opnsense:arp","ip":null,"name":null,"attachment":null,"vlan":null}'))
        review.stage_capture(db, Capture(source="opnsense:arp", captured_at=datetime.now(UTC),
                                         observations=[Observation(mac="02:00:00:00:00:88", method="arp")]), "test", 60)
        remaining = {row["mac"] for row in db.execute("SELECT mac FROM sightings")}
    assert remaining == {"02:00:00:00:00:88"}
    sources = {s["id"]: s for s in client.get("/api/v1/sources").json()}
    assert sources["horaco:fdb"]["status"] == "stale"


def test_edgeswitch_lldp_and_tagged_only_vlans():
    from homenet_tools.edgeswitch import normalize_tables

    lldp_data = {
        "names": {"1": "0/1"},
        "bridge": {"1": "1"},
        "lldp": {"100.1.1": "u7-livingroom"},
        "lldp_port": {"100.1.1": "eth0"},
    }
    neighbors = normalize_tables(lldp_data, "neighbors", "EdgeSwitch1")
    assert neighbors.records[0].refs == {
        "device": "device:edgeswitch1",
        "observed_neighbor": "port:edgeswitch1/1",
    }
    port_data = {name: {} for name in ("names", "admin", "oper", "speed", "bridge", "pvid", "egress", "untagged")}
    port_data["names"] = {"1": "0/1"}
    port_data["bridge"] = {"1": "1"}
    port_data["egress"] = {"15": "80"}
    port_data["untagged"] = {"50": "80"}
    ports = normalize_tables(port_data, "ports", "LabSwitch")
    assert ports.records[1].refs["device"] == "device:labswitch"
    assert ports.records[1].data["tagged"] == [15]
    assert ports.records[1].data["untagged"] == []


def test_opnsense_multi_ip_and_unrelated_nat_rule():
    from homenet_tools.opnsense import interfaces, internet_egress

    result = interfaces({
        "ix0": {"ipv4": [
            {"ipaddr": "192.0.2.1", "subnetbits": 24},
            {"ipaddr": "192.0.2.2", "subnetbits": 24},
        ]}
    }, "routelord")
    iface = next(r for r in result.records if r.kind == "interface")
    assert iface.data["addresses"] == ["192.0.2.1", "192.0.2.2"]
    egress = internet_egress(
        [{"destination": "default", "proto": "ipv4", "netif": "igc0", "gateway": "192.0.2.254"}],
        {"igc0": {"ipv4": [{"ipaddr": "192.0.2.1"}]}, "wg0": {"identifier": "opt2"}},
        [{"interface": "wan", "if": "igc0"}],
        {"filter": {"general": {"snat_mode": {"hybrid": {"selected": 1}}}}},
        [
            {"enabled": True, "ipprotocol": "inet", "interface": "wan", "target": "", "is_automatic": True},
            {"enabled": True, "ipprotocol": "inet", "interface": "wg_custom", "target": "10.0.0.1"},
        ],
        "routelord",
    )
    assert egress.records[0].data["nat_status"] == "resolved"
    assert egress.records[0].data["nat_addresses"] == ["192.0.2.1"]


def test_security_headers_and_body_size_limit(client, monkeypatch):
    response = client.get("/health/live")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in response.headers["content-security-policy"]
    monkeypatch.setenv("HOMENET_MAX_BODY_BYTES", "64")
    assert login(client).status_code == 413 or client.post(
        "/api/v1/session", headers=HEADERS, json={"username": "a" * 80, "password": "b" * 80}
    ).status_code == 413


def test_cli_tokens_backup_and_wiki_parser(tmp_path, monkeypatch, capsys):
    import sys
    from homenet import cli
    from homenet.wiki import seed

    db_file = tmp_path / "cli.sqlite3"
    monkeypatch.setenv("HOMENET_DB", str(db_file))
    command.upgrade(Config("alembic.ini"), "head")

    for argv in (
        ["homenet", "token", "reader-job"],
        ["homenet", "staging-token", "edge-job", "edgeswitch:ports"],
        ["homenet", "revoke", "reader-job"],
        ["homenet", "backup", str(tmp_path / "backup.sqlite3")],
    ):
        monkeypatch.setattr(sys, "argv", argv)
        cli.main()
    assert (tmp_path / "backup.sqlite3").is_file()
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 2

    wiki_dir = tmp_path / "wiki" / "network"
    wiki_dir.mkdir(parents=True)
    (wiki_dir / "devices.md").write_text("| 10.1.0.1 | routelord | 02:00:00:00:00:01 | router | Main |\n")
    (wiki_dir / "index.md").write_text("| 15 | Main | 10.1.15.0/24 | 10.1.15.1 | Primary |\n")
    (wiki_dir / "patch-panel.md").write_text("## Patch panel\n| 1 | Office |\n")
    records = seed(tmp_path / "wiki")
    assert any(r.id == "vlan:15" for r in records)
    assert any(r.id == "jack:house/1" for r in records)


def _sample_siteplan() -> dict:
    return {
        "format": "siteplan",
        "version": 1,
        "unit": "m",
        "name": "Test Property",
        "site": {"width_m": 24, "height_m": 18, "north_deg": 0, "grid_m": 0.25},
        "buildings": [
            {
                "id": "bld_house",
                "name": "House",
                "origin_m": [2, 2],
                "rotation_deg": 0,
                "footprint": [[0, 0], [10, 0], [10, 8], [0, 8]],
            },
            {
                "id": "bld_garage",
                "name": "Garage",
                "origin_m": [14, 2],
                "rotation_deg": 0,
                "footprint": [[0, 0], [6, 0], [6, 5], [0, 5]],
            },
        ],
        "levels": [
            {
                "id": "lvl_outdoor",
                "building_id": None,
                "name": "Garden",
                "ordinal": 0,
                "elevation_m": 0,
                "ceiling_height_m": None,
                "path_prefix": ["Garden"],
            },
            {
                "id": "lvl_house_0",
                "building_id": "bld_house",
                "name": "House Ground",
                "ordinal": 0,
                "elevation_m": 0,
                "ceiling_height_m": 2.5,
                "path_prefix": ["House_ground"],
            },
            {
                "id": "lvl_house_1",
                "building_id": "bld_house",
                "name": "House 2nd Floor",
                "ordinal": 1,
                "elevation_m": 2.8,
                "ceiling_height_m": 2.4,
                "path_prefix": ["House_upper"],
            },
        ],
        "walls": [
            {
                "id": "w_north",
                "level_id": "lvl_house_0",
                "a": [0, 0],
                "b": [10, 0],
                "thickness_m": 0.24,
                "kind": "exterior",
                "openings": [
                    {"id": "op_door", "kind": "door", "offset_m": 4.0, "width_m": 1.0, "swing": "in-left"},
                ],
            },
        ],
        "zones": [
            {
                "id": "z_bed",
                "level_id": "lvl_house_0",
                "parent_id": None,
                "slug": "bedroom",
                "name": "Bedroom",
                "kind": "bedroom",
                "polygon": [[0, 0], [4, 0], [4, 4], [0, 4]],
            },
            {
                "id": "z_table",
                "level_id": "lvl_house_0",
                "parent_id": "z_bed",
                "slug": "table",
                "name": "Table",
                "kind": "furniture",
                "polygon": [[1, 1], [3, 1], [3, 2], [1, 2]],
            },
            {
                "id": "z_west_wing",
                "level_id": "lvl_house_0",
                "parent_id": None,
                "slug": "west_wing",
                "name": "West Wing",
                "kind": "custom",
                "polygon": [[0, 0], [5, 0], [5, 8], [0, 8]],
            },
            {
                "id": "z_upper_bed",
                "level_id": "lvl_house_1",
                "parent_id": None,
                "slug": "bedroom",
                "name": "Upper Bedroom",
                "kind": "bedroom",
                "polygon": [[0, 0], [4, 0], [4, 4], [0, 4]],
            },
        ],
        "fixtures": [
            {
                "id": "fix_stairs",
                "level_id": "lvl_house_0",
                "kind": "stairs",
                "label": "Up",
                "x_m": 4.5,
                "y_m": 1.0,
                "width_m": 1.1,
                "height_m": 2.6,
                "rotation_deg": 0,
                "connects_level_id": "lvl_house_1",
            },
        ],
    }


def test_floorplan_validation_and_colocated_placements(client):
    assert login(client).status_code == 200

    # Empty initially
    initial = client.get("/api/v1/floorplan")
    assert initial.status_code == 200
    assert initial.json()["plan"] is None
    assert initial.json()["placements"] == []

    # Save valid multi-building, multi-story, overlapping-zone plan (with smaller custom 2nd-floor footprint)
    plan = _sample_siteplan()
    plan["levels"][2]["footprint"] = [[0, 0], [6, 0], [6, 5], [0, 5]]
    saved = client.put("/api/v1/floorplan", headers=HEADERS, json=plan)
    assert saved.status_code == 200, saved.text
    assert saved.json()["plan"]["name"] == "Test Property"
    assert saved.json()["plan"]["levels"][2]["footprint"] == [[0.0, 0.0], [6.0, 0.0], [6.0, 5.0], [0.0, 5.0]]

    # Reject zero-area custom level footprint
    zero_fp = _sample_siteplan()
    zero_fp["levels"][2]["footprint"] = [[0, 0], [5, 0], [5, 0]]
    assert client.put("/api/v1/floorplan", headers=HEADERS, json=zero_fp).status_code == 422

    # Reject duplicate sibling path on same level
    dup_plan = _sample_siteplan()
    dup_plan["zones"].append({
        "id": "z_bed_dup",
        "level_id": "lvl_house_0",
        "parent_id": None,
        "slug": "bedroom",
        "name": "Duplicate Bedroom",
        "kind": "bedroom",
        "polygon": [[5, 0], [9, 0], [9, 4], [5, 4]],
    })
    assert client.put("/api/v1/floorplan", headers=HEADERS, json=dup_plan).status_code == 422

    # Reject invalid ADR 0004 segment (contains dot or wildcard)
    bad_seg_plan = _sample_siteplan()
    bad_seg_plan["zones"][0]["slug"] = "bad.slug"
    assert client.put("/api/v1/floorplan", headers=HEADERS, json=bad_seg_plan).status_code == 422

    # Create two local devices and place them co-located on the same shelf with different z_m
    for dev_id, name in [("device:sw1", "Core Switch"), ("device:ap1", "Bedroom AP")]:
        res = client.put(
            f"/api/v1/inventory/{dev_id}",
            headers=HEADERS,
            json={"id": dev_id, "kind": "device", "name": name, "data": {"role": "switch"}, "refs": {}},
        )
        assert res.status_code == 200, res.text

    p1 = client.put(
        "/api/v1/placements/device:sw1",
        headers=HEADERS,
        json={
            "level_id": "lvl_house_0",
            "x_m": 2.0,
            "y_m": 1.5,
            "z_m": 0.8,
            "mount": "shelf",
            "location_segments": ["House_ground", "bedroom", "table", "shelf_1"],
        },
    )
    assert p1.status_code == 200, p1.text
    assert p1.json()["location_path"] == "House_ground.bedroom.table.shelf_1"

    p2 = client.put(
        "/api/v1/placements/device:ap1",
        headers=HEADERS,
        json={
            "level_id": "lvl_house_0",
            "x_m": 2.0,
            "y_m": 1.5,
            "z_m": 1.4,
            "mount": "shelf",
            "attrs": {"height": "mid", "blank": "   "},
            "location_segments": ["House_ground", "bedroom", "table", "shelf_2"],
        },
    )
    assert p2.status_code == 200, p2.text
    assert p2.json()["location_path"] == "House_ground.bedroom.table.shelf_2"
    assert p2.json()["attrs"] == {"height": "mid"}

    # Reject wildcard segment in placement path
    bad_p = client.put(
        "/api/v1/placements/device:ap1",
        headers=HEADERS,
        json={
            "level_id": "lvl_house_0",
            "x_m": 2.0,
            "y_m": 1.5,
            "location_segments": ["House_ground", "*"],
        },
    )
    assert bad_p.status_code == 422

    # Placements appear both on /floorplan and embedded on /overview entries
    fp = client.get("/api/v1/floorplan").json()
    assert len(fp["placements"]) == 2
    overview = client.get("/api/v1/overview").json()
    by_id = {r["id"]: r for r in overview["records"]}
    assert by_id["device:sw1"]["placement"]["location_path"] == "House_ground.bedroom.table.shelf_1"
    assert by_id["device:ap1"]["placement"]["z_m"] == 1.4

    # Deleting a local device cleans up its placement; explicit DELETE removes placement
    assert client.delete("/api/v1/placements/device:ap1", headers=HEADERS).status_code == 200
    assert client.delete("/api/v1/inventory/device:sw1", headers=HEADERS).status_code == 200
    assert client.get("/api/v1/floorplan").json()["placements"] == []

    # Removing a level in PUT /floorplan parks orphaned placements on that level
    assert client.put(
        "/api/v1/placements/device:ap1",
        headers=HEADERS,
        json={"level_id": "lvl_house_1", "x_m": 1.5, "y_m": 1.5, "location_segments": ["House_upper", "bedroom"]},
    ).status_code == 200
    trimmed = _sample_siteplan()
    trimmed["levels"] = [lvl for lvl in trimmed["levels"] if lvl["id"] != "lvl_house_1"]
    trimmed["zones"] = [z for z in trimmed["zones"] if z["level_id"] != "lvl_house_1"]
    trimmed["fixtures"] = [f for f in trimmed["fixtures"] if f["connects_level_id"] != "lvl_house_1"]
    res_trim = client.put("/api/v1/floorplan", headers=HEADERS, json=trimmed)
    assert res_trim.status_code == 200, res_trim.text
    assert res_trim.json()["placements"] == []

    # Viewer cannot modify or delete floorplan or placements
    assert login(client, "reader").status_code == 200
    assert client.get("/api/v1/floorplan").status_code == 200
    assert client.put("/api/v1/floorplan", headers=HEADERS, json=plan).status_code == 403
    assert client.delete("/api/v1/floorplan", headers=HEADERS).status_code == 403
    assert client.put(
        "/api/v1/placements/device:ap1",
        headers=HEADERS,
        json={"level_id": "lvl_house_0", "x_m": 1, "y_m": 1, "location_segments": ["House_ground"]},
    ).status_code == 403

    # Admin DELETE /floorplan wipes plan and placements cleanly
    assert login(client).status_code == 200
    assert client.put(
        "/api/v1/placements/device:ap1",
        headers=HEADERS,
        json={"level_id": "lvl_house_0", "x_m": 2.0, "y_m": 1.5, "location_segments": ["House_ground", "bedroom"]},
    ).status_code == 200
    deleted = client.delete("/api/v1/floorplan", headers=HEADERS)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["plan"] is None
    assert deleted.json()["placements"] == []
    after_del = client.get("/api/v1/floorplan").json()
    assert after_del["plan"] is None
    assert after_del["placements"] == []


def test_floorplan_upstream_sync_and_fallback(client, monkeypatch):
    from homenet import floorplan as fp_mod

    fp_mod.reset_sync_cache()
    monkeypatch.setenv("HOMENET_SITEPLAN_URL", "http://siteplan.test")
    monkeypatch.setenv("HOMENET_SITEPLAN_PUBLIC_URL", "https://siteplan.k8s.int.kotelett.no")
    monkeypatch.setenv("HOMENET_SITEPLAN_TOKEN", "read-tok")

    state = {"down": False, "hits": 0, "etag": '"home:4"'}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer read-tok"
        assert str(request.url) == "http://siteplan.test/api/v1/plan"
        if state["down"]:
            raise httpx.ConnectError("upstream offline")
        state["hits"] += 1
        if request.headers.get("If-None-Match") == state["etag"]:
            return httpx.Response(304)
        return httpx.Response(
            200,
            headers={"ETag": state["etag"]},
            json={
                "id": "home",
                "name": "Home",
                "revision": 4,
                "updated_at": "2026-12-03T12:00:00Z",
                "plan": _sample_siteplan(),
            },
        )

    transport = httpx.MockTransport(handler)
    orig_client = httpx.Client
    monkeypatch.setattr(fp_mod.httpx, "Client", lambda **kw: orig_client(transport=transport, **kw))

    assert login(client).status_code == 200

    res = client.get("/api/v1/floorplan")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["managed_externally"] is True
    assert body["plan_id"] == "home"
    assert body["revision"] == 4
    assert body["editor_url"] == "https://siteplan.k8s.int.kotelett.no/?plan=home"
    assert body["plan"]["name"] == "Test Property"
    assert state["hits"] == 1

    # Forced sync sends If-None-Match and receives 304 without rewriting plan
    sync_res = client.post("/api/v1/floorplan/sync", headers=HEADERS)
    assert sync_res.status_code == 200, sync_res.text
    assert state["hits"] == 2

    # When upstream is down, GET still serves cached SQLite copy with stale=True
    state["down"] = True
    fp_mod._sync_state["last_check"] = 0.0
    fallback = client.get("/api/v1/floorplan")
    assert fallback.status_code == 200
    fb = fallback.json()
    assert fb["stale"] is True
    assert fb["plan"]["name"] == "Test Property"

    # Explicit POST /sync returns 502 while upstream is down
    assert client.post("/api/v1/floorplan/sync", headers=HEADERS).status_code == 502
    fp_mod.reset_sync_cache()


def test_patch_panel_dual_side_and_wall_jack_connect(client):
    assert login(client).status_code == 200

    # Create a patch panel with a single-sided port, a wall jack, and two switches with ports
    records = [
        {"id": "panel:p1", "kind": "panel", "name": "House patch panel", "data": {}, "refs": {}},
        {"id": "port:panel/p1/2/front", "kind": "port", "name": "2", "data": {"side": "front", "label": "Garage"}, "refs": {"panel": "panel:p1"}},
        {"id": "jack:p1/2", "kind": "jack", "name": "Garage", "data": {}, "refs": {}},
        {"id": "device:sw-core", "kind": "device", "name": "Core Switch", "data": {"role": "switch"}, "refs": {}},
        {"id": "port:sw-core/1", "kind": "port", "name": "1", "data": {}, "refs": {"device": "device:sw-core"}},
        {"id": "port:sw-core/2", "kind": "port", "name": "2", "data": {}, "refs": {"device": "device:sw-core"}},
        {"id": "device:sw-garage", "kind": "device", "name": "Garage Switch", "data": {"role": "switch"}, "refs": {}},
        {"id": "port:sw-garage/1", "kind": "port", "name": "1", "data": {}, "refs": {"device": "device:sw-garage"}},
    ]
    for rec in records:
        res = client.put(f"/api/v1/inventory/{rec['id']}", headers=HEADERS, json=rec)
        assert res.status_code == 200, res.text

    # 1. Connect rear side of patch panel port 2 -> Garage wall jack (auto-creates rear pass_through port!)
    rear_res = client.post(
        "/api/v1/cables/connect",
        headers=HEADERS,
        json={"endpoint_a": "port:panel/p1/2/front", "side_a": "rear", "endpoint_b": "jack:p1/2"},
    )
    assert rear_res.status_code == 200, rear_res.text
    rear_cable = rear_res.json()
    assert rear_cable["refs"]["a"] == "port:panel/p1/2/rear"
    assert rear_cable["refs"]["b"] == "jack:p1/2"

    # 2. Connect front side of patch panel port 2 -> Core Switch port 1
    front_res = client.post(
        "/api/v1/cables/connect",
        headers=HEADERS,
        json={"endpoint_a": "port:panel/p1/2/front", "side_a": "front", "endpoint_b": "port:sw-core/1"},
    )
    assert front_res.status_code == 200, front_res.text
    assert front_res.json()["refs"]["a"] == "port:panel/p1/2/front"
    assert front_res.json()["refs"]["b"] == "port:sw-core/1"

    # 3. Connect Garage Switch port 1 to the front of single-sided Garage wall jack
    #    (auto-splits jack:p1/2/rear and moves the rear panel cable cleanly!)
    far_res = client.post(
        "/api/v1/cables/connect",
        headers=HEADERS,
        json={"endpoint_a": "jack:p1/2", "side_a": "front", "endpoint_b": "port:sw-garage/1"},
    )
    assert far_res.status_code == 200, far_res.text
    assert far_res.json()["refs"]["a"] == "jack:p1/2"
    assert far_res.json()["refs"]["b"] == "port:sw-garage/1"

    # Verify full end-to-end chain exists: sw-core/1 <-> panel 2 front <-> panel 2 rear <-> jack rear <-> jack front <-> sw-garage/1
    ov = client.get("/api/v1/overview").json()
    by_id = {n["id"]: n for n in ov["topology"]["nodes"]}
    assert by_id["port:panel/p1/2/rear"]["refs"]["pass_through"] == "port:panel/p1/2/front"
    assert by_id["jack:p1/2/rear"]["refs"]["pass_through"] == "jack:p1/2"
    assert by_id[rear_cable["id"]]["refs"] == {"a": "port:panel/p1/2/rear", "b": "jack:p1/2/rear"}

    # 4. Replace front patch cord to Core Switch port 2 without disturbing rear cable
    rep_res = client.post(
        "/api/v1/cables/connect",
        headers=HEADERS,
        json={"endpoint_a": "port:panel/p1/2/front", "side_a": "front", "endpoint_b": "port:sw-core/2", "replace": True},
    )
    assert rep_res.status_code == 200, rep_res.text
    assert rep_res.json()["refs"]["b"] == "port:sw-core/2"
    ov2 = client.get("/api/v1/overview").json()
    by_id2 = {n["id"]: n for n in ov2["topology"]["nodes"]}
    assert rear_cable["id"] in by_id2
    assert front_res.json()["id"] not in by_id2


def test_delete_wiki_only_network_and_oui_lookup(client):
    assert login(client).status_code == 200
    legacy_net = store.record("network", "Legacy phone subnet", "10.1.7.0/24", cidr="10.1.7.0/24")
    live_net = store.record("network", "MAIN", "10.1.5.0/24", cidr="10.1.5.0/24")
    with store.connect(write=True) as db:
        store.insert(db, "wiki", legacy_net, store.now())
        store.insert(db, "wiki", live_net, store.now())
        store.insert(db, "opnsense:interfaces", live_net, store.now())
        store.save_observations(
            db,
            [
                store.Observation(scope="homelab", mac="a0:85:e3:27:79:74", method="arp", ip="10.1.50.210"),
                store.Observation(scope="homelab", mac="6e:72:15:f2:33:db", method="lease", ip="10.1.90.104", name="iPhone"),
            ],
            "opnsense:arp",
            store.now(),
        )

    # Wiki-only unused network can be deleted cleanly
    res = client.delete(f"/api/v1/inventory/{legacy_net.id}", headers=HEADERS)
    assert res.status_code == 200, res.text
    assert client.get(f"/api/v1/inventory/{legacy_net.id}").status_code == 404

    # Live collector network cannot be deleted directly
    assert client.delete(f"/api/v1/inventory/{live_net.id}", headers=HEADERS).status_code == 404

    # Sightings include vendor + locally_administered enrichment
    sights = {s["mac"]: s for s in client.get("/api/v1/sightings?unidentified=true").json()}
    assert sights["a0:85:e3:27:79:74"]["vendor"] == "Espressif"
    assert sights["a0:85:e3:27:79:74"]["locally_administered"] is False
    assert sights["6e:72:15:f2:33:db"]["vendor"] is None
    assert sights["6e:72:15:f2:33:db"]["locally_administered"] is True

    # On-demand OUI lookup endpoint
    esp = client.get("/api/v1/oui/lookup", params={"q": "a0:85:e3:27:79:74"})
    assert esp.status_code == 200
    assert esp.json()["vendor"] == "Espressif"
    assert esp.json()["prefix"] == "a0:85:e3"
    assert esp.json()["locally_administered"] is False

    laa = client.get("/api/v1/oui/lookup", params={"q": "6e-72-15"})
    assert laa.status_code == 200
    assert laa.json()["vendor"] is None
    assert laa.json()["locally_administered"] is True
    assert client.get("/api/v1/oui/lookup", params={"q": "123"}).status_code == 422







def test_floorplan_switch_preserves_placements_and_validators(client, monkeypatch):
    from homenet import floorplan as fp
    fp.reset_sync_cache()
    monkeypatch.setenv("HOMENET_SITEPLAN_URL", "http://siteplan.test")
    plan = _sample_siteplan()
    plan["fixtures"][0]["kind"] = "sofa"
    plan["walls"][0]["thickness_m"] = 0.01
    state = dict(id="home", revision=1, plan=plan)
    seen = []

    def response(req):
        seen.append(req.headers.get("If-None-Match"))
        return httpx.Response(200, json=state, headers={"etag": str(state["revision"])})

    with httpx.Client(transport=httpx.MockTransport(response)) as http, store.connect(write=True) as db:
        def sync():
            return fp.snapshot(db, force_sync=True, client=http)

        assert sync().revision == 1
        fp.set_placement(db, "device:one", fp.DevicePlacementInput(
            level_id="lvl_house_1", x_m=1, y_m=2, location_segments=["Office"]), "admin")
        state.update(revision=2, plan={"version":2})
        assert sync().stale
        assert sync().revision == 1
        assert seen[-1] == "1"
        state.update(revision=3, id="cabin", plan=plan)
        assert sync().placements == []
        fp.reset_sync_cache()
        state.update(revision=4, id="home")
        assert sync().placements[0].record_id == "device:one"
