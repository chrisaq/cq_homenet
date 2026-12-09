import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  buildLogicalArchitecture,
  buildPatchPanelViews,
  buildPhysicalBackbone,
  buildSwitchPortViews,
  buildVlanSwitchMatrix,
  compareValues,
  hostPlacement,
} from './topology.ts';
import type { Entry, Link, Sighting } from './api.ts';

function entry(id: string, kind: string, name: string, refs: Record<string, string> = {}, data: Record<string, unknown> = {}): Entry {
  return { id, kind, name, refs, data, dataset: 'local', updated_at: '2026-12-01T00:00:00+00:00', location_id: null, alternatives: [] };
}

describe('compareValues', () => {
  it('sorts IPv4 addresses numerically instead of lexicographically', () => {
    const ips = ['10.1.0.10', '10.1.0.2', '10.1.0.100', '10.1.0.1'];
    assert.deepEqual([...ips].sort(compareValues), ['10.1.0.1', '10.1.0.2', '10.1.0.10', '10.1.0.100']);
  });

  it('sorts IPv6 addresses numerically and puts IPv4 before IPv6', () => {
    const values = ['2001:db8::10', '2001:db8::2', '192.0.2.1'];
    assert.deepEqual([...values].sort(compareValues), ['192.0.2.1', '2001:db8::2', '2001:db8::10']);
  });

  it('uses numeric collation for non-IP labels', () => {
    assert.deepEqual(['Port 10', 'Port 2', 'Port 1'].sort(compareValues), ['Port 1', 'Port 2', 'Port 10']);
  });
});

describe('hostPlacement (physical)', () => {
  const sw = entry('device:sw1', 'device', 'Switch 1', {}, { role: 'switch' });
  const sw2 = entry('device:sw2', 'device', 'Switch 2', {}, { role: 'switch' });
  const ap = entry('device:ap1', 'device', 'AP 1', {}, { role: 'ap' });
  const apUplink = entry('port:sw1/1', 'port', '1', { device: sw.id });
  const access = entry('port:sw1/2', 'port', '2', { device: sw.id });
  const swTrunk = entry('port:sw1/3', 'port', '3', { device: sw.id });
  const sw2Trunk = entry('port:sw2/1', 'port', '1', { device: sw2.id });
  const apPort = entry('port:ap1/eth0', 'port', 'eth0', { device: ap.id });
  const laptop = entry('host:laptop', 'host', 'Laptop');
  const nas = entry('host:nas', 'host', 'NAS');
  const phone = entry('host:phone', 'host', 'Phone');
  const links: Link[] = [
    { id: 'cable:1', source: apUplink.id, target: apPort.id, relation: 'cable', record_id: 'cable:1', status: 'documented' },
    { id: 'cable:2', source: swTrunk.id, target: sw2Trunk.id, relation: 'cable', record_id: 'cable:2', status: 'documented' },
  ];

  it('prefers Wi-Fi over FDB, resolves leaf AP uplinks, and blocks inter-switch trunks', () => {
    const sightings: Sighting[] = [
      {
        id: 's1', mac: '02:00:00:00:00:01', host_id: laptop.id, candidates: [laptop.id], last_seen: '2026-12-01T00:00:00Z',
        evidence: [
          { dataset: 'edgeswitch:fdb', method: 'fdb', ip: null, name: null, attachment: apUplink.id, vlan: 15, last_seen: '2026-12-01T00:00:00Z', active: true },
          { dataset: 'unifi:clients', method: 'wifi', ip: null, name: null, attachment: ap.id, vlan: 15, last_seen: '2026-12-01T00:00:00Z', active: true },
        ],
      },
      {
        id: 's2', mac: '02:00:00:00:00:02', host_id: nas.id, candidates: [nas.id], last_seen: '2026-12-01T00:00:00Z',
        evidence: [
          { dataset: 'edgeswitch:fdb', method: 'fdb', ip: null, name: null, attachment: swTrunk.id, vlan: 15, last_seen: '2026-12-01T00:00:00Z', active: true },
          { dataset: 'edgeswitch:fdb', method: 'fdb', ip: null, name: null, attachment: access.id, vlan: 15, last_seen: '2026-12-01T00:00:00Z', active: true },
        ],
      },
      {
        id: 's3', mac: '02:00:00:00:00:03', host_id: phone.id, candidates: [phone.id], last_seen: '2026-12-01T00:00:00Z',
        evidence: [
          { dataset: 'edgeswitch:fdb', method: 'fdb', ip: null, name: null, attachment: swTrunk.id, vlan: 15, last_seen: '2026-12-01T00:00:00Z', active: true },
          { dataset: 'edgeswitch:fdb', method: 'fdb', ip: null, name: null, attachment: apUplink.id, vlan: 15, last_seen: '2026-12-01T00:00:00Z', active: true },
        ],
      },
    ];
    const result = hostPlacement([sw, sw2, ap, apUplink, access, swTrunk, sw2Trunk, apPort, laptop, nas, phone], links, sightings, true);
    assert.deepEqual([...result.placed].sort(), [laptop.id, nas.id, phone.id]);
    assert.equal(result.edges.find(e => e.source === laptop.id)?.target, ap.id);
    assert.equal(result.edges.find(e => e.source === nas.id)?.target, access.id);
    assert.equal(result.edges.find(e => e.source === phone.id)?.target, ap.id);
    assert.equal(result.edges.find(e => e.source === phone.id)?.status, 'Via AP uplink');
  });
});

describe('hostPlacement (logical)', () => {
  const broad = entry('network:10.1.0.0/16', 'network', 'Supernet', {}, { cidr: '10.1.0.0/16' });
  const specific = entry('network:10.1.15.0/24', 'network', 'Main', { vlan: 'vlan:15' }, { cidr: '10.1.15.0/24' });
  const host = entry('host:srv', 'host', 'Server', {}, { reference_ip: '10.1.15.20' });
  const vlanOnly = entry('host:iot', 'host', 'Sensor');

  it('picks longest-prefix CIDR match and falls back to VLAN tag', () => {
    const sightings: Sighting[] = [
      {
        id: 's3', mac: '02:00:00:00:00:03', host_id: vlanOnly.id, candidates: [vlanOnly.id], last_seen: '2026-12-01T00:00:00Z',
        evidence: [{ dataset: 'edgeswitch:fdb', method: 'fdb', ip: null, name: null, attachment: null, vlan: 15, last_seen: '2026-12-01T00:00:00Z', active: true }],
      },
    ];
    const result = hostPlacement([broad, specific, host, vlanOnly], [], sightings, false);
    assert.equal(result.edges.find(e => e.source === host.id)?.target, specific.id);
    assert.equal(result.edges.find(e => e.source === host.id)?.status, 'Address');
    assert.equal(result.edges.find(e => e.source === vlanOnly.id)?.target, specific.id);
    assert.equal(result.edges.find(e => e.source === vlanOnly.id)?.status, 'VLAN');
  });
});

describe('buildPhysicalBackbone & buildPatchPanelViews', () => {
  const router = entry('device:routelord', 'device', 'routelord', {}, { role: 'router' });
  const sw = entry('device:sw1', 'device', 'sw1', {}, { role: 'switch' });
  const erx = entry('device:erx', 'device', 'erx', {}, { role: 'switch' });
  const panel = entry('panel:house', 'panel', 'House panel');
  const rPort = entry('port:routelord/ix0', 'port', 'ix0', { device: router.id }, { status: 'active' });
  const swPort5 = entry('port:sw1/5', 'port', '5', { device: sw.id }, { port_number: 5, status: 'Link Up', speed_mbps: 10000 });
  const swPort4 = entry('port:sw1/4', 'port', '4', { device: sw.id }, { port_number: 4, status: 'Link Up', speed_mbps: 100 });
  const pFront = entry('port:panel/house/4/front', 'port', '4', { panel: panel.id }, { side: 'front', label: 'Livingroom' });
  const pRear = entry('port:panel/house/4/rear', 'port', '4', { panel: panel.id, pass_through: pFront.id }, { side: 'rear', label: 'Livingroom' });
  const jack = entry('jack:house/4', 'jack', 'Livingroom');
  const erxPort = entry('port:erx/0', 'port', 'eth0', { device: erx.id });
  const cable1 = entry('cable:r-sw', 'cable', 'r-sw', { a: rPort.id, b: swPort5.id }, { status: 'documented' });
  const cable2 = entry('cable:sw-p4', 'cable', 'sw-p4', { a: swPort4.id, b: pFront.id }, { status: 'documented' });
  const cable3 = entry('cable:p4-j4', 'cable', 'p4-j4', { a: pRear.id, b: jack.id }, { status: 'documented' });
  const cable4 = entry('cable:j4-erx', 'cable', 'j4-erx', { a: jack.id, b: erxPort.id }, { status: 'documented' });
  const dupNeighbor = entry('neighbor:sw1/1', 'neighbor', 'erx', { device: sw.id, observed_neighbor: swPort4.id }, { local_port_number: '4' });

  const records = [router, sw, erx, panel, rPort, swPort5, swPort4, pFront, pRear, jack, erxPort, cable1, cable2, cable3, cable4, dupNeighbor];
  const links: Link[] = [
    { id: cable1.id, source: rPort.id, target: swPort5.id, relation: 'cable', record_id: cable1.id, status: 'documented' },
    { id: cable2.id, source: swPort4.id, target: pFront.id, relation: 'cable', record_id: cable2.id, status: 'documented' },
    { id: 'pt:4', source: pRear.id, target: pFront.id, relation: 'pass_through', record_id: pRear.id, status: 'documented' },
    { id: cable3.id, source: pRear.id, target: jack.id, relation: 'cable', record_id: cable3.id, status: 'documented' },
    { id: cable4.id, source: jack.id, target: erxPort.id, relation: 'cable', record_id: cable4.id, status: 'documented' },
  ];

  it('collapses ports and patch-panel chains into direct top-down device edges and deduplicates LLDP', () => {
    const graph = buildPhysicalBackbone(records, links, [], { showUnmappedLldp: true });
    assert.deepEqual(graph.nodes.map(n => n.id).sort(), ['device:erx', 'device:routelord', 'device:sw1']);
    assert.equal(graph.edges.length, 2);
    const topEdge = graph.edges.find(e => e.source === router.id && e.target === sw.id);
    assert.ok(topEdge);
    assert.match(topEdge.label, /10G/);
    assert.equal(topEdge.tier, '10g');
    const panelEdge = graph.edges.find(e => e.source === sw.id && e.target === erx.id);
    assert.ok(panelEdge);
    assert.match(panelEdge.label, /Panel #4/);
    assert.match(panelEdge.label, /Livingroom/);
  });

  it('builds structured patch panel rows with front switch and far device', () => {
    const panels = buildPatchPanelViews(records, links);
    assert.equal(panels.length, 1);
    assert.equal(panels[0].rows[0].frontLink?.device.id, sw.id);
    assert.equal(panels[0].rows[0].jack?.id, jack.id);
    assert.equal(panels[0].rows[0].farDevice?.device.id, erx.id);
  });

  it('builds switch port view groups with uplink info', () => {
    const groups = buildSwitchPortViews(records, links, []);
    const swGroup = groups.find(g => g.device.id === sw.id);
    assert.ok(swGroup);
    assert.equal(swGroup.upCount, 2);
    const p4 = swGroup.ports.find(p => p.portNumber === 4);
    assert.equal(p4?.uplinkTarget?.device.id, erx.id);
    assert.match(p4?.uplinkTarget?.viaPanel ?? '', /Panel #4/);
  });

  it('orients external remote networks and modems above the router and enriches WAN egress', () => {
    const ext = entry('device:isp', 'device', 'ISP Fiber / Internet', {}, { role: 'external' });
    const extPort = entry('port:isp/uplink', 'port', 'uplink', { device: ext.id }, { status: 'up' });
    const modem = entry('device:ont', 'device', 'ISP Media Converter', {}, { role: 'modem' });
    const modemWan = entry('port:ont/wan', 'port', 'wan', { device: modem.id }, { status: 'up' });
    const modemLan = entry('port:ont/lan', 'port', 'lan', { device: modem.id }, { status: 'up' });
    const rWan = entry('port:routelord/igc0', 'port', 'igc0', { device: router.id }, { status: 'up', os_name: 'igc0' });
    const wanIface = entry('interface:routelord/igc0', 'interface', 'igc0', { device: router.id }, { os_name: 'igc0' });
    const eg4 = entry('egress:v4', 'egress', 'Internet IPv4', { device: router.id, interface: wanIface.id }, { family: 4, nat_addresses: ['88.91.201.37'] });
    const cExtModem = entry('cable:ext-ont', 'cable', 'Fiber to ONT', { a: extPort.id, b: modemWan.id });
    const cModemRouter = entry('cable:ont-router', 'cable', 'ONT to Router', { a: modemLan.id, b: rWan.id });

    const wanRecords = [router, ext, extPort, modem, modemWan, modemLan, rWan, wanIface, eg4, cExtModem, cModemRouter];
    const wanLinks: Link[] = [
      { id: cExtModem.id, source: extPort.id, target: modemWan.id, relation: 'cable', record_id: cExtModem.id, status: 'documented' },
      { id: cModemRouter.id, source: modemLan.id, target: rWan.id, relation: 'cable', record_id: cModemRouter.id, status: 'documented' },
    ];

    const graph = buildPhysicalBackbone(wanRecords, wanLinks, []);
    // No duplicate synthetic Internet WAN node when external node is physically cabled
    assert.ok(!graph.nodes.some(n => n.id.startsWith('wan:')));
    const extNode = graph.nodes.find(n => n.id === ext.id);
    assert.equal(extNode?.category, 'external');
    assert.equal(extNode?.subtitle, '88.91.201.37');
    // Edges orient top-down: external -> modem -> router
    assert.ok(graph.edges.some(e => e.source === ext.id && e.target === modem.id));
    assert.ok(graph.edges.some(e => e.source === modem.id && e.target === router.id));
  });

  it('infers link status and speed for unpolled AP ports from active cabled switch ports, not planned cables', () => {
    const hasivo = entry('device:hasivo', 'device', 'hasivo-dc', {}, { role: 'switch' });
    const hasivoP2 = entry('port:hasivo/2', 'port', '2', { device: hasivo.id }, { port_number: 2, status: 'Link Up', speed_mbps: 2500 });
    const hasivoP3 = entry('port:hasivo/3', 'port', '3', { device: hasivo.id }, { port_number: 3, status: 'Link Up', speed_mbps: 2500 });
    const apActive = entry('device:u7-livingroom', 'device', 'u7-livingroom', {}, { role: 'ap' });
    const apActiveEth = entry('port:u7-livingroom/eth0', 'port', 'eth0', { device: apActive.id }, {});
    const apPlanned = entry('device:u7-planned', 'device', 'u7-planned', {}, { role: 'ap' });
    const apPlannedEth = entry('port:u7-planned/eth0', 'port', 'eth0', { device: apPlanned.id }, {});
    const testRecords = [hasivo, hasivoP2, hasivoP3, apActive, apActiveEth, apPlanned, apPlannedEth];
    const testLinks: Link[] = [
      { id: 'c:active', source: hasivoP2.id, target: apActiveEth.id, relation: 'cable', record_id: 'c:active', status: 'documented' },
      { id: 'c:planned', source: hasivoP3.id, target: apPlannedEth.id, relation: 'cable', record_id: 'c:planned', status: 'planned' },
    ];

    const groups = buildSwitchPortViews(testRecords, testLinks, []);
    const activeGroup = groups.find(g => g.device.id === apActive.id)!;
    assert.equal(activeGroup.upCount, 1);
    assert.equal(activeGroup.totalCount, 1);
    assert.equal(activeGroup.ports[0].status, 'up');
    assert.equal(activeGroup.ports[0].statusInferred, true);
    assert.equal(activeGroup.ports[0].speedMbps, 2500);
    assert.equal(activeGroup.ports[0].speedLabel, '2.5G');

    const plannedGroup = groups.find(g => g.device.id === apPlanned.id)!;
    assert.equal(plannedGroup.upCount, 0);
    assert.equal(plannedGroup.ports[0].status, 'unknown');
    assert.equal(plannedGroup.ports[0].statusInferred, false);

    const graph = buildPhysicalBackbone(testRecords, testLinks, []);
    const activeNode = graph.nodes.find(n => n.id === apActive.id)!;
    assert.equal(activeNode.linkState, 'up');
    assert.ok(activeNode.meta.includes('1/1 ports up'));
  });
});

describe('buildLogicalArchitecture & buildVlanSwitchMatrix', () => {
  const router = entry('device:routelord', 'device', 'routelord', {}, { role: 'router' });
  const sw = entry('device:sw1', 'device', 'sw1', {}, { role: 'switch' });
  const swPort = entry('port:sw1/1', 'port', '1', { device: sw.id }, { port_number: 1, pvid: 1, untagged: [1], tagged: [11] });
  const wanIface = entry('interface:routelord/igc0', 'interface', 'igc0', { device: router.id }, { os_name: 'igc0' });
  const emptyIface = entry('interface:routelord/lo0', 'interface', 'lo0', { device: router.id }, { os_name: 'lo0' });
  const vlan11 = entry('vlan:11', 'vlan', 'SERVERS', {}, { tag: 11 });
  const iface11 = entry('interface:routelord/vlan011', 'interface', 'vlan011', { device: router.id, vlan: vlan11.id }, { os_name: 'vlan011' });
  const netA = entry('network:10.1.1.0/24', 'network', '10.1.1.0/24', { gateway_interface: iface11.id, vlan: vlan11.id }, { cidr: '10.1.1.0/24', gateway: '10.1.1.1' });
  const netB = entry('network:10.1.10.0/24', 'network', '10.1.10.0/24', { gateway_interface: iface11.id, vlan: vlan11.id }, { cidr: '10.1.10.0/24', gateway: '10.1.10.1' });
  const eg4 = entry('egress:v4', 'egress', 'IPv4', { device: router.id, interface: wanIface.id }, { family: 4, nat_addresses: ['198.51.100.1'] });
  const host = entry('host:srv1', 'host', 'srv1', {}, { reference_ip: '10.1.1.2' });

  it('merges multi-CIDR VLANs into one segment card and hides empty kernel interfaces', () => {
    const result = buildLogicalArchitecture([router, sw, swPort, wanIface, emptyIface, vlan11, iface11, netA, netB, eg4, host], [], []);
    assert.equal(result.segments.length, 1);
    assert.deepEqual(result.segments[0].cidrs, ['10.1.1.0/24', '10.1.10.0/24']);
    assert.equal(result.segments[0].hosts.length, 1);
    assert.ok(!result.nodes.some(n => n.id.includes('lo0')));
    assert.deepEqual(result.nodes.map(n => n.id), ['logical:wan', router.id, 'seg:vlan:11']);
  });

  it('builds VLAN x switch port matrix', () => {
    const matrix = buildVlanSwitchMatrix([sw, swPort, vlan11, netA]);
    const row11 = matrix.rows.find(r => r.tag === 11);
    assert.ok(row11);
    assert.equal(row11.bySwitch.get(sw.id)?.tagged.length, 1);
    const row1 = matrix.rows.find(r => r.tag === 1);
    assert.equal(row1?.bySwitch.get(sw.id)?.untagged.length, 1);
  });
});
