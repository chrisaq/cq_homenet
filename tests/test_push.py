import json
import os
import subprocess
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

from homenet import api, push, store
from homenet_tools import hasivo, horaco

HEADERS = {"X-Homenet-Write": "1", "Origin": "http://testserver"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HOMENET_DB", str(tmp_path / "homenet.sqlite3"))
    monkeypatch.setenv("HOMENET_ORIGIN", "http://testserver")
    monkeypatch.setenv("HOMENET_INSECURE_COOKIE", "1")
    monkeypatch.delenv("HOMENET_OPNSENSE_URL", raising=False)
    monkeypatch.delenv("HOMENET_OPNSENSE_WRITE_KEY", raising=False)
    monkeypatch.delenv("HOMENET_OPNSENSE_WRITE_SECRET", raising=False)
    monkeypatch.delenv("HOMENET_PUSHER_URL", raising=False)
    monkeypatch.delenv("HOMENET_PUSHER_TOKEN", raising=False)
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, env=os.environ)
    with store.connect(write=True) as db:
        db.execute("INSERT INTO users VALUES ('operator','admin',?)", (api.passwords.hash("secret-pass"),))
        db.execute("INSERT INTO users VALUES ('reader','viewer',?)", (api.passwords.hash("reader-pass"),))
        db.execute("INSERT INTO tokens VALUES (?,'service-tok',?)", (store.digest("svc-token"), store.now()))
    with TestClient(api.app) as tc:
        yield tc


def login(client, username="operator", password="secret-pass"):
    return client.post("/api/v1/session", headers=HEADERS, json={"username": username, "password": password})


def test_push_permissions_and_next_ip_suggestion(client):
    assert client.get("/api/v1/push/capabilities").status_code == 401
    assert login(client, "reader", "reader-pass").status_code == 200
    assert client.get("/api/v1/push/history").status_code == 403
    assert client.post("/api/v1/push/opnsense/hosts/plan", headers=HEADERS, json={"action": "create"}).status_code == 403
    assert client.post(
        "/api/v1/push/opnsense/hosts/plan",
        headers={**HEADERS, "Authorization": "Bearer svc-token"},
        json={"action": "create"},
    ).status_code == 403

    assert login(client).status_code == 200
    caps = client.get("/api/v1/push/capabilities").json()
    assert caps["opnsense_dnsmasq"] is False
    assert caps["switches"] == []

    # Seed subnet + DHCP pool + existing reservations
    with store.connect(write=True) as db:
        store.insert(db, "opnsense:interfaces", store.record("network", "10.1.50.0/24", cidr="10.1.50.0/24", gateway="10.1.50.1"), store.now())
        store.insert(db, "opnsense:pools", store.record("pool", "IOT pool", "p1", start="10.1.50.100", end="10.1.50.250"), store.now())
        store.insert(db, "opnsense:hosts", store.record("reservation", "dev1", "u1", ips=["10.1.50.10"], macs=["02:00:00:00:00:10"]), store.now())
        store.insert(db, "opnsense:hosts", store.record("dns", "dev2", "u2", hostname="dev2", domain="int.kotelett.no", ips=["10.1.50.11"]), store.now())

    res = client.get("/api/v1/push/opnsense/next-ip", params={"network_id": "network:10.1.50.0/24"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["suggested_ip"] == "10.1.50.12"
    assert body["in_dhcp_pool"] is False


def test_opnsense_dnsmasq_plan_apply_drift_and_rollback(client, monkeypatch):
    assert login(client).status_code == 200
    monkeypatch.setenv("HOMENET_OPNSENSE_URL", "https://opnsense.test")
    monkeypatch.setenv("HOMENET_OPNSENSE_WRITE_KEY", "wk")
    monkeypatch.setenv("HOMENET_OPNSENSE_WRITE_SECRET", "ws")

    with store.connect(write=True) as db:
        store.insert(db, "opnsense:pools", store.record("pool", "IOT pool", "p1", start="10.1.50.100", end="10.1.50.250"), store.now())

    opn_state = {
        "rows": [
            {"uuid": "u-existing", "host": "aduro", "domain": "int.kotelett.no", "ip": "10.1.50.21", "hwaddr": "aa:bb:cc:dd:ee:01", "descr": "Stove"},
        ],
        "reconfigured": 0,
        "next_id": 1,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/dnsmasq/settings/search_host":
            return httpx.Response(200, json={"rows": opn_state["rows"], "total": len(opn_state["rows"])})
        if path == "/api/dnsmasq/settings/add_host":
            body = json.loads(request.content)["host"]
            uid = f"u-new-{opn_state['next_id']}"
            opn_state["next_id"] += 1
            opn_state["rows"].append({"uuid": uid, **body})
            return httpx.Response(200, json={"result": "saved", "uuid": uid})
        if path.startswith("/api/dnsmasq/settings/set_host/"):
            uid = path.rsplit("/", 1)[-1]
            body = json.loads(request.content)["host"]
            for row in opn_state["rows"]:
                if row["uuid"] == uid:
                    row.update(body)
                    return httpx.Response(200, json={"result": "saved"})
            return httpx.Response(200, json={"result": "failed"})
        if path.startswith("/api/dnsmasq/settings/del_host/"):
            uid = path.rsplit("/", 1)[-1]
            opn_state["rows"] = [r for r in opn_state["rows"] if r["uuid"] != uid]
            return httpx.Response(200, json={"result": "deleted"})
        if path == "/api/dnsmasq/service/reconfigure":
            opn_state["reconfigured"] += 1
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(404)

    monkeypatch.setattr(
        push,
        "_opnsense_write_client",
        lambda: httpx.AsyncClient(base_url="https://opnsense.test", transport=httpx.MockTransport(handler)),
    )

    # 1. Duplicate IP blocked with 409
    dup = client.post(
        "/api/v1/push/opnsense/hosts/plan",
        headers=HEADERS,
        json={"action": "create", "host": "other", "domain": "int.kotelett.no", "ip": "10.1.50.21", "hwaddr": "a0:85:e3:27:79:74"},
    )
    assert dup.status_code == 409

    # 2. Plan inside DHCP pool + private MAC triggers warnings
    warn_plan = client.post(
        "/api/v1/push/opnsense/hosts/plan",
        headers=HEADERS,
        json={"action": "create", "host": "sensor1", "domain": "int.kotelett.no", "ip": "10.1.50.150", "hwaddr": "6e:72:15:f2:33:db"},
    )
    assert warn_plan.status_code == 200, warn_plan.text
    wp = warn_plan.json()
    codes = {w["code"] for w in wp["warnings"]}
    assert {"private_mac", "ip_in_dhcp_pool"} <= codes
    # Apply without acknowledging warnings fails with 422
    assert client.post(
        f"/api/v1/push/{wp['id']}/apply",
        headers=HEADERS,
        json={"fingerprint": wp["fingerprint"], "acknowledge_warnings": False},
    ).status_code == 422

    # 3. Clean plan + apply + immediate auto-publish into overview
    clean_plan = client.post(
        "/api/v1/push/opnsense/hosts/plan",
        headers=HEADERS,
        json={"action": "create", "host": "esp32-living", "domain": "int.kotelett.no", "ip": "10.1.50.22", "hwaddr": "a0:85:e3:27:79:74", "descr": "Sensor"},
    )
    assert clean_plan.status_code == 200, clean_plan.text
    cp = clean_plan.json()
    assert cp["warnings"] == []

    applied = client.post(
        f"/api/v1/push/{cp['id']}/apply",
        headers=HEADERS,
        json={"fingerprint": cp["fingerprint"]},
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "applied"
    assert opn_state["reconfigured"] == 1

    # Verify auto-published into Homenet overview immediately
    ov = client.get("/api/v1/overview").json()
    ids = {r["id"] for r in ov["records"]}
    assert "host:esp32-living" in ids
    assert f"reservation:{applied.json()['after']['uuid']}" in ids
    assert f"dns:{applied.json()['after']['uuid']}" in ids

    # 4. Drift check: warn_plan's old fingerprint must now abort with 409
    drift = client.post(
        f"/api/v1/push/{wp['id']}/apply",
        headers=HEADERS,
        json={"fingerprint": wp["fingerprint"], "acknowledge_warnings": True},
    )
    assert drift.status_code == 409

    # 5. Rollback plan deletes the newly created host cleanly
    rb_plan = client.post(f"/api/v1/push/{cp['id']}/rollback-plan", headers=HEADERS)
    assert rb_plan.status_code == 200, rb_plan.text
    rb = rb_plan.json()
    assert rb["action"] == "delete"
    rb_apply = client.post(
        f"/api/v1/push/{rb['id']}/apply",
        headers=HEADERS,
        json={"fingerprint": rb["fingerprint"], "acknowledge_warnings": True},
    )
    assert rb_apply.status_code == 200, rb_apply.text
    assert all(r["host"] != "esp32-living" for r in opn_state["rows"])
    assert len(client.get("/api/v1/push/history").json()) >= 3


def test_hasivo_apply_port_vlan_and_uplink_guardrails(client, monkeypatch):
    # Unit-test hasivo.apply_port_vlan directly with an in-memory fake HasivoSwitch
    state = {
        "ports": {
            1: {"pvid": 1, "state": "Enable", "link": "Link Down", "speed": ""},
            2: {"pvid": 1, "state": "Enable", "link": "Link Up", "speed": "2500M"},
            3: {"pvid": 1, "state": "Enable", "link": "Link Up", "speed": "2500M"},
            4: {"pvid": 1, "state": "Enable", "link": "Link Up", "speed": "1000M"},
            5: {"pvid": 1, "state": "Enable", "link": "Link Up", "speed": "10000M"},
            6: {"pvid": 1, "state": "Enable", "link": "Link Up", "speed": "5000M"},
        },
        "vlans": {
            1: {"name": "default", "untagged": {1, 2, 3, 4, 5, 6}, "tagged": set()},
            50: {"name": "IOT", "untagged": set(), "tagged": {5, 6}},
        },
        "saved": 0,
    }

    class FakeHasivo:
        nports = 6

        def __init__(self, dry_run=False):
            self.dry_run = dry_run

        def fetch_ports(self):
            return {k: dict(v) for k, v in state["ports"].items()}

        def fetch_vlans(self):
            return {k: {"name": v["name"], "untagged": set(v["untagged"]), "tagged": set(v["tagged"])} for k, v in state["vlans"].items()}

        def write_vlan(self, vid, name, untagged, tagged):
            assert not self.dry_run
            state["vlans"][vid] = {"name": name, "untagged": set(untagged), "tagged": set(tagged)}

        def set_pvid(self, ports, pvid, accept_code):
            assert not self.dry_run
            for p in ports:
                state["ports"][p]["pvid"] = pvid

        def save(self):
            assert not self.dry_run
            state["saved"] += 1

    # Dry-run makes zero mutations
    dry = hasivo.apply_port_vlan(
        "hasivo-dc", 1, pvid=50, untagged=[50], tagged=[], dry_run=True,
        switch_factory=FakeHasivo,
    )
    assert dry["before"] == {"pvid": 1, "untagged": [1], "tagged": []}
    assert dry["after"] == {"pvid": 50, "untagged": [50], "tagged": []}
    assert state["saved"] == 0
    assert state["ports"][1]["pvid"] == 1

    # Apply mutates, saves to flash, verifies, and returns normalized records
    applied = hasivo.apply_port_vlan(
        "hasivo-dc", 1, pvid=50, untagged=[50], tagged=[], dry_run=False,
        expected_fingerprint=dry["fingerprint"], save=True, switch_factory=FakeHasivo,
    )
    assert applied["saved"] is True
    assert applied["verified"] is True
    assert state["saved"] == 1
    assert state["ports"][1]["pvid"] == 50
    assert 1 in state["vlans"][50]["untagged"]
    assert 1 not in state["vlans"][1]["untagged"]

    # Now test API-level uplink & Management VLAN 1 danger guardrail via mocked pusher
    assert login(client).status_code == 200
    monkeypatch.setenv("HOMENET_PUSHER_URL", "http://pusher.test")
    monkeypatch.setenv("HOMENET_PUSHER_TOKEN", "ptok")
    with store.connect(write=True) as db:
        store.insert(db, "opnsense:interfaces", store.record("device", "routelord", role="router"), store.now())
        store.insert(db, "opnsense:interfaces", store.record("port", "ix0", "routelord/ix0", refs={"device": "device:routelord"}), store.now())
        store.insert(db, "hasivo:hasivo-dc:ports", store.record("device", "hasivo-dc", role="switch"), store.now())
        store.insert(db, "hasivo:hasivo-dc:ports", store.record("port", "5", "hasivo-dc/5", refs={"device": "device:hasivo-dc"}), store.now())
        store.insert(db, "local", store.record("cable", "uplink", "r-h5", refs={"a": "port:routelord/ix0", "b": "port:hasivo-dc/5"}, status="documented"), store.now())

    def pusher_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/switches/hasivo-dc/port-vlan":
            body = json.loads(request.content)
            res = hasivo.apply_port_vlan(
                "hasivo-dc",
                body["port"],
                pvid=body.get("pvid"),
                untagged=body.get("untagged", []),
                tagged=body.get("tagged", []),
                dry_run=body.get("dry_run", False),
                expected_fingerprint=body.get("expected_fingerprint"),
                save=body.get("save", True),
                switch_factory=FakeHasivo,
            )
            return httpx.Response(200, json=res)
        return httpx.Response(404)

    monkeypatch.setattr(
        push,
        "_pusher_client",
        lambda: httpx.AsyncClient(base_url="http://pusher.test", transport=httpx.MockTransport(pusher_handler)),
    )

    # Removing VLAN 1 on uplink port 5 (cabled to routelord) triggers danger warning!
    danger_plan = client.post(
        "/api/v1/push/switches/port-vlan/plan",
        headers=HEADERS,
        json={"device": "hasivo-dc", "port": 5, "pvid": 50, "untagged": [50], "tagged": []},
    )
    assert danger_plan.status_code == 200, danger_plan.text
    dp = danger_plan.json()
    assert any(w["severity"] == "danger" and w["code"] == "management_vlan_lockout" for w in dp["warnings"])

    # Blocked without allow_dangerous=True
    assert client.post(
        f"/api/v1/push/{dp['id']}/apply",
        headers=HEADERS,
        json={"fingerprint": dp["fingerprint"], "acknowledge_warnings": True, "allow_dangerous": False},
    ).status_code == 422


def test_horaco_bitmask_pvid_parsing_and_apply():
    assert horaco.encode_vlan_bitmask([1]) == "2"
    assert horaco.encode_vlan_bitmask([15]) == "32768"
    assert horaco.encode_vlan_bitmask([50]) == ",262144"
    assert horaco.encode_vlan_bitmask([15, 50]) == "32768,262144"

    cfg_html = """
    <br>interface ge1/1
    <br>&nbsp;switchport mode trunk
    <br>&nbsp;switchport trunk allowed vlan add 15
    <br>!
    <br>interface ge1/4
    <br>&nbsp;switchport access vlan 15
    <br>!
    <br>interface ge1/6
    <br>!
    """
    pvids = horaco.parse_running_config_pvids(cfg_html)
    assert pvids == {1: 1, 4: 15, 6: 1}

    # Simulate HORACO firmware 7.3.3 HTTP endpoints
    horaco_state = {
        "vlans": {
            1: {"untagged": set(range(1, 11)) - {4}, "tagged": set()},
            15: {"untagged": {4}, "tagged": {1, 8}},
            50: {"untagged": set(), "tagged": {1, 8}},
        },
        "pvids": {p: (15 if p == 4 else 1) for p in range(1, 11)},
        "saved": 0,
        "requests": [],
    }

    def render_ports():
        return "".join(
            f"<tr><td></td><td>{p}</td><td>&nbsp;</td><td>2.5G/FULL</td><td>AUTO/AUTO</td><td>Enable</td><td>Disable</td><td>1522</td><td>---</td></tr>"
            for p in range(1, 11)
        )

    def render_vlans():
        out = []
        for vid, v in sorted(horaco_state["vlans"].items()):
            u = ",".join(str(p) for p in sorted(v["untagged"]))
            t = ",".join(str(p) for p in sorted(v["tagged"]))
            out.append(f"<tr><td>{vid}</td><td>v{vid}</td><td>S</td><td>[U] : {u} [T] : {t}</td><td>Delete</td></tr>")
        return "".join(out)

    def render_cfg():
        lines = []
        for p in range(1, 11):
            lines.append(f"<br>interface {'ge' if p <= 8 else 'xe'}1/{p}")
            if horaco_state["pvids"][p] != 1:
                lines.append(f"<br>&nbsp;switchport access vlan {horaco_state['pvids'][p]}")
            lines.append("<br>!")
        return "\n".join(lines)

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        page = params.get("pageName")
        horaco_state["requests"].append((page, params))
        if page == "portCfg":
            return httpx.Response(200, text=render_ports())
        if page == "vlanStatic":
            return httpx.Response(200, text=render_vlans())
        if page == "currentCfgFile":
            if params.get("applyChanges") == "1":
                horaco_state["saved"] += 1
            return httpx.Response(200, text=render_cfg())
        if page == "vlanAccessPort" and params.get("applyChanges") == "1":
            p = int(params["ssiSelectedPortIndex"])
            assert params["ssiPvid"] == horaco.encode_vlan_bitmask([50])
            for v in horaco_state["vlans"].values():
                v["untagged"].discard(p)
                v["tagged"].discard(p)
            horaco_state["vlans"][50]["untagged"].add(p)
            horaco_state["pvids"][p] = 50
            return httpx.Response(200, text="ok")
        return httpx.Response(404)

    factory = lambda: httpx.Client(base_url="http://horaco.test", transport=httpx.MockTransport(handler))
    dry = horaco.apply_port_vlan(6, pvid=50, untagged=[50], tagged=[], dry_run=True, client_factory=factory)
    assert dry["before"] == {"pvid": 1, "untagged": [1], "tagged": []}
    assert dry["after"] == {"pvid": 50, "untagged": [50], "tagged": []}
    assert horaco_state["saved"] == 0

    res = horaco.apply_port_vlan(
        6, pvid=50, untagged=[50], tagged=[], dry_run=False,
        expected_fingerprint=dry["fingerprint"], save=True, client_factory=factory,
    )
    assert res["verified"] is True
    assert res["saved"] is True
    assert horaco_state["saved"] == 1
    assert horaco_state["pvids"][6] == 50
