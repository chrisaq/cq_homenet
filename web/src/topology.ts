import type { Entry, Link, Sighting } from './api';

export type MapNode = {
  id: string;
  recordId: string;
  label: string;
  role: string;
  category: string;
  location: string;
  subtitle: string;
  meta: string[];
  linkState: '' | 'up' | 'down';
  vlanTag?: number;
  width?: number;
  height?: number;
};

export type MapEdge = {
  id: string;
  source: string;
  target: string;
  recordId: string;
  label: string;
  tier: '10g' | 'multi' | '1g' | '100m' | 'planned' | 'lldp' | 'logical';
};

export type HostAttachmentSummary = {
  host: Entry;
  ip: string | null;
  macs: string[];
  active: boolean;
  via: string;
  targetId: string;
  targetLabel: string;
  deviceId: string | null;
};

export type SwitchPortItem = {
  port: Entry;
  portNumber: number | null;
  displayName: string;
  status: 'up' | 'down' | 'unknown';
  statusInferred?: boolean;
  speedMbps: number | null;
  speedLabel: string;
  pvid: number | null;
  untagged: number[];
  tagged: number[];
  uplinkTarget: { device: Entry; port?: Entry; viaPanel?: string; cableId: string; planned: boolean } | null;
  hosts: HostAttachmentSummary[];
};

export type SwitchPortGroup = {
  device: Entry;
  locationName: string;
  managementIp: string | null;
  upCount: number;
  totalCount: number;
  ports: SwitchPortItem[];
};

export type PatchPanelRow = {
  portNumber: number;
  label: string;
  frontPort: Entry;
  rearPort?: Entry;
  frontLink: { device: Entry; port: Entry; cable: Entry; planned: boolean } | null;
  jack?: Entry;
  farDevice: { device: Entry; port?: Entry; cable?: Entry } | null;
  rearCable?: Entry;
};

export type PatchPanelGroup = {
  panel: Entry;
  locationName: string;
  rows: PatchPanelRow[];
};

export type LogicalSegment = {
  id: string;
  recordId: string;
  title: string;
  subtitle: string;
  vlanTag: number | null;
  vlan?: Entry;
  interfaces: Entry[];
  networks: Entry[];
  pools: Entry[];
  ssids: Entry[];
  cidrs: string[];
  gateways: string[];
  hosts: Array<{
    host: Entry;
    ip: string | null;
    mac: string | null;
    active: boolean;
    reason: string;
    physicalLabel: string | null;
    physicalTargetId: string | null;
  }>;
  activeHostCount: number;
  switchNames: string[];
};

export type VlanMatrixSwitch = {
  device: Entry;
  untagged: Array<{ port: Entry; label: string }>;
  tagged: Array<{ port: Entry; label: string }>;
};

export type VlanMatrixRow = {
  tag: number;
  name: string;
  vlanId: string | null;
  cidrs: string[];
  bySwitch: Map<string, VlanMatrixSwitch>;
};

const VLAN_PALETTE = ['#2f7d6e', '#1f5f8b', '#2b8a9b', '#b5651d', '#9e3b52', '#6b5b95', '#3d7a3e', '#a46b24'];

export function vlanColor(tag: number | null | undefined): string {
  if (tag == null) return '#5c727a';
  if (tag === 1) return '#4b6b78';
  const index = Math.abs(tag * 7 + (tag % 5)) % VLAN_PALETTE.length;
  return VLAN_PALETTE[index];
}

export function formatSpeed(raw: unknown): string {
  const value = Number(raw);
  if (!Number.isFinite(value) || value <= 0) return '';
  if (value >= 1000) {
    const g = value / 1000;
    return `${Number.isInteger(g) ? g : g.toFixed(1)}G`;
  }
  return `${value}M`;
}

export function parseLinkState(raw: unknown): 'up' | 'down' | 'unknown' {
  const value = String(raw ?? '').trim().toLowerCase();
  if (!value) return 'unknown';
  if (['up', 'link up', '1', 'active', 'online', 'connected'].includes(value)) return 'up';
  if (['down', 'link down', '2', 'inactive', 'offline', 'no carrier'].includes(value)) return 'down';
  return 'unknown';
}

function parseSpeedMbps(raw: unknown): number | null {
  const value = Number(raw);
  return Number.isFinite(value) && value > 0 ? value : null;
}

export function effectivePortLink(
  port: Entry,
  farPort?: Entry | null,
  planned = false,
): { status: 'up' | 'down' | 'unknown'; speedMbps: number | null; inferred: boolean } {
  const ownStatus = parseLinkState(port.data.status);
  const ownSpeed = parseSpeedMbps(port.data.speed_mbps);
  if (ownStatus === 'unknown' && farPort && !planned) {
    const peerStatus = parseLinkState(farPort.data.status);
    if (peerStatus !== 'unknown') {
      const peerSpeed = peerStatus === 'up' ? parseSpeedMbps(farPort.data.speed_mbps) : null;
      return { status: peerStatus, speedMbps: ownSpeed ?? peerSpeed, inferred: true };
    }
  }
  if (ownStatus === 'up' && ownSpeed == null && farPort && !planned && parseLinkState(farPort.data.status) === 'up') {
    return { status: ownStatus, speedMbps: parseSpeedMbps(farPort.data.speed_mbps), inferred: false };
  }
  return { status: ownStatus, speedMbps: ownSpeed, inferred: false };
}

function speedTier(speedMbps: number | null, planned: boolean): MapEdge['tier'] {
  if (planned) return 'planned';
  if (speedMbps == null || speedMbps <= 0) return '1g';
  if (speedMbps >= 10000) return '10g';
  if (speedMbps >= 2500) return 'multi';
  if (speedMbps >= 1000) return '1g';
  return '100m';
}

function address(value: string): [number, bigint] | undefined {
  const ipv4 = value.split('.');
  if (ipv4.length === 4 && ipv4.every(part => /^\d{1,3}$/.test(part) && Number(part) < 256)) {
    return [32, ipv4.reduce((total, part) => (total << 8n) + BigInt(part), 0n)];
  }
  const halves = value.toLowerCase().split('::');
  const left = halves[0].split(':').filter(Boolean);
  const right = halves[1]?.split(':').filter(Boolean) ?? [];
  const gap = 8 - left.length - right.length;
  if (!value.includes(':') || halves.length > 2 || (halves.length === 1 ? gap !== 0 : gap < 1)) return;
  const groups = [...left, ...Array<string>(gap).fill('0'), ...right];
  if (!groups.every(group => /^[0-9a-f]{1,4}$/.test(group))) return;
  return [128, groups.reduce((total, group) => (total << 16n) + BigInt('0x' + group), 0n)];
}

export function compareValues(a: unknown, b: unknown) {
  const left = String(a ?? '');
  const right = String(b ?? '');
  const ipA = address(left.split('/')[0]);
  const ipB = address(right.split('/')[0]);
  if (ipA && ipB) return ipA[0] - ipB[0] || (ipA[1] < ipB[1] ? -1 : ipA[1] > ipB[1] ? 1 : 0);
  return left.localeCompare(right, undefined, { numeric: true, sensitivity: 'base' });
}

function prefixMatch(ip: string, cidr: string) {
  const [base, prefix] = cidr.split('/');
  const value = address(ip);
  const network = address(base);
  const bits = Number(prefix);
  if (!value || !network || value[0] !== network[0] || !Number.isInteger(bits) || bits < 0 || bits > value[0]) return -1;
  const shift = BigInt(value[0] - bits);
  return (value[1] >> shift) === (network[1] >> shift) ? bits : -1;
}

export function buildCableAdjacency(links: Link[], includePlanned = false) {
  const adj = new Map<string, Array<{ to: string; link: Link }>>();
  for (const link of links) {
    if (!includePlanned && link.status === 'planned') continue;
    if (!['cable', 'pass_through'].includes(link.relation)) continue;
    for (const [from, to] of [[link.source, link.target], [link.target, link.source]]) {
      const list = adj.get(from) ?? [];
      list.push({ to, link });
      adj.set(from, list);
    }
  }
  return adj;
}

export function tracePortToFarDevice(startPortId: string, byId: Map<string, Entry>, adj: Map<string, Array<{ to: string; link: Link }>>) {
  const startPort = byId.get(startPortId);
  const startDeviceId = startPort?.refs.device;
  if (!startPort || !startDeviceId) return null;

  const visited = new Set<string>([startPortId]);
  const queue: Array<{ id: string; hops: Entry[]; firstCable: Link | null; planned: boolean }> = [
    { id: startPortId, hops: [], firstCable: null, planned: false },
  ];

  while (queue.length > 0) {
    const current = queue.shift()!;
    for (const { to, link } of adj.get(current.id) ?? []) {
      if (visited.has(to)) continue;
      visited.add(to);
      const node = byId.get(to);
      if (!node) continue;
      const firstCable = current.firstCable ?? (link.relation === 'cable' ? link : null);
      const planned = current.planned || link.status === 'planned';
      if (node.refs.device && node.refs.device !== startDeviceId) {
        const farDevice = byId.get(node.refs.device);
        if (farDevice && !farDevice.data.retired) {
          return {
            farDevice,
            farPort: node,
            hops: current.hops,
            cableId: firstCable?.record_id ?? link.record_id,
            planned,
          };
        }
      }
      queue.push({ id: to, hops: [...current.hops, node], firstCable, planned });
    }
  }
  return null;
}

function physicalPlacement(records: Entry[], links: Link[], sightings: Sighting[], hosts: Entry[]) {
  const byId = new Map(records.map(row => [row.id, row]));
  const adj = buildCableAdjacency(links, false);
  const documented = new Set(records.filter(row => row.refs.device && adj.has(row.id)).map(row => row.refs.device));

  // Classify every cabled device port:
  // - blocked: connects to a switch/router (inter-switch trunk) -> FDB traffic here is transit, not directly attached
  // - leafApByPort: connects ONLY to a leaf AP (role === 'ap' with no other cabled devices) -> FDB traffic here belongs to that AP
  const deviceCablePeers = new Map<string, Set<string>>();
  const portTrace = new Map<string, ReturnType<typeof tracePortToFarDevice>>();
  for (const port of records.filter(row => row.kind === 'port' && row.refs.device && adj.has(row.id))) {
    const found = tracePortToFarDevice(port.id, byId, adj);
    if (found) {
      portTrace.set(port.id, found);
      const peers = deviceCablePeers.get(port.refs.device) ?? new Set<string>();
      peers.add(found.farDevice.id);
      deviceCablePeers.set(port.refs.device, peers);
    }
  }

  const blocked = new Set<string>();
  const leafApByPort = new Map<string, Entry>();
  for (const [portId, found] of portTrace) {
    if (!found) continue;
    const far = found.farDevice;
    const farPeers = deviceCablePeers.get(far.id)?.size ?? 0;
    if (far.kind === 'device' && far.data.role === 'ap' && farPeers <= 1) {
      leafApByPort.set(portId, far);
    } else {
      blocked.add(portId);
    }
  }

  const placed = new Set<string>();
  const edges: Link[] = [];
  const unplaced: Entry[] = [];
  for (const host of hosts) {
    if (documented.has(host.id)) {
      placed.add(host.id);
      continue;
    }
    const evidence = sightings.filter(item => item.host_id === host.id).flatMap(item => item.evidence)
      .filter(row => row.active && row.attachment);
    const wifi = new Set<string>();
    const wired = new Set<string>();
    const viaAp = new Set<string>();
    for (const row of evidence) {
      const target = byId.get(row.attachment!);
      if (!target) continue;
      const device = byId.get(target.refs.device) ?? target;
      if (device.kind !== 'device' || device.data.retired) continue;
      if (row.method === 'wifi' && target.kind === 'device') wifi.add(target.id);
      if (row.method === 'fdb' && target.kind === 'port') {
        const leafAp = leafApByPort.get(target.id);
        if (leafAp) viaAp.add(leafAp.id);
        else if (!blocked.has(target.id)) wired.add(target.id);
      }
    }
    const candidates = wifi.size ? wifi : wired.size ? wired : viaAp;
    if (candidates.size !== 1) {
      unplaced.push(host);
      continue;
    }
    const target = [...candidates][0];
    placed.add(host.id);
    const status = wifi.size ? 'Wi-Fi association' : wired.size ? 'MAC learned' : 'Via AP uplink';
    edges.push({
      id: host.id + '/observed/' + target,
      source: host.id,
      target,
      status,
      relation: 'host_attachment',
      record_id: host.id,
    });
  }
  return { edges, placed, unplaced };
}

export function hostPlacement(records: Entry[], links: Link[], sightings: Sighting[], physical: boolean) {
  const hosts = records.filter(row => row.kind === 'host' && !row.data.retired);
  if (physical) return physicalPlacement(records, links, sightings, hosts);
  const networks = records.filter(row => row.kind === 'network');
  const reservations = records.filter(row => row.kind === 'reservation');
  const edges: Link[] = [];
  const placed = new Set<string>();
  const unplaced: Entry[] = [];
  for (const host of hosts) {
    const active = sightings.filter(item => item.host_id === host.id).flatMap(item => item.evidence)
      .filter(item => item.active);
    const targets = new Map<string, string>();
    const ips = new Set([
      ...active.map(item => item.ip), host.data.reference_ip, host.data.ip,
      ...reservations.filter(row => row.refs.host === host.id)
        .flatMap(row => Array.isArray(row.data.ips) ? row.data.ips : []),
    ].filter((ip): ip is string => typeof ip === 'string'));
    for (const ip of ips) {
      const matches = networks.map(row => ({ row, bits: prefixMatch(ip, String(row.data.cidr)) }));
      const best = Math.max(-1, ...matches.map(match => match.bits));
      if (best >= 0) for (const match of matches.filter(match => match.bits === best)) targets.set(match.row.id, 'Address');
    }
    if (targets.size === 0) {
      const tags = new Set(active.map(item => item.vlan).filter(tag => tag != null));
      for (const row of networks) {
        if ([...tags].some(tag => row.refs.vlan === 'vlan:' + tag)) targets.set(row.id, 'VLAN');
      }
    }
    if (!targets.size) unplaced.push(host);
    else {
      placed.add(host.id);
      for (const [target, status] of targets) edges.push({
        id: host.id + '/' + target, source: host.id, target,
        status, relation: 'host_attachment', record_id: host.id,
      });
    }
  }
  return { edges, placed, unplaced };
}

function deviceIp(device: Entry, records: Entry[]): string | null {
  if (typeof device.data.ip === 'string' && device.data.ip) return device.data.ip;
  if (typeof device.data.reference_ip === 'string' && device.data.reference_ip) return device.data.reference_ip;
  const reservation = records.find(r => r.kind === 'reservation' && r.refs.host === device.id);
  if (reservation && Array.isArray(reservation.data.ips) && typeof reservation.data.ips[0] === 'string') {
    return reservation.data.ips[0];
  }
  return null;
}

function shortPortName(port: Entry): string {
  const num = port.data.port_number;
  if (typeof num === 'number') return port.name.startsWith('SFP') ? port.name : `p${num}`;
  if (/^\d+$/.test(port.name)) return `p${port.name}`;
  return port.name;
}

function hopsLabel(hops: Entry[]): string {
  const parts: string[] = [];
  for (const hop of hops) {
    if (hop.kind === 'port' && hop.refs.panel) {
      const label = `Panel #${hop.name}`;
      if (!parts.includes(label)) parts.push(label);
    } else if (hop.kind === 'jack' && hop.data.side !== 'rear') {
      if (!parts.includes(hop.name)) parts.push(hop.name);
    }
  }
  return parts.join(' → ');
}

function negotiatedSpeed(a: Entry, b: Entry): number | null {
  const speeds = [Number(a.data.speed_mbps), Number(b.data.speed_mbps)].filter(n => Number.isFinite(n) && n > 0);
  if (!speeds.length) return null;
  return Math.min(...speeds);
}

export function buildPhysicalBackbone(
  records: Entry[],
  links: Link[],
  sightings: Sighting[],
  options: { showUnmappedLldp?: boolean } = {},
): { nodes: MapNode[]; edges: MapEdge[] } {
  const activeRecords = records.filter(r => !r.data.retired);
  const byId = new Map(activeRecords.map(r => [r.id, r]));
  const devices = activeRecords.filter(r => r.kind === 'device');
  const egressList = activeRecords.filter(r => r.kind === 'egress');
  const placement = hostPlacement(activeRecords, links, sightings, true);

  // Count attached hosts per device (either directly attached to device or to one of its ports)
  const hostCountByDevice = new Map<string, number>();
  for (const edge of placement.edges) {
    const target = byId.get(edge.target);
    const devId = target?.kind === 'device' ? target.id : target?.refs.device;
    if (devId) hostCountByDevice.set(devId, (hostCountByDevice.get(devId) ?? 0) + 1);
  }

  // Collapse device-to-device cable paths (including through patch panel/jacks)
  const adj = buildCableAdjacency(links, true);
  type RawLink = {
    aDev: Entry; aPort: Entry; bDev: Entry; bPort: Entry;
    hops: Entry[]; cableId: string; planned: boolean; speedMbps: number | null;
  };
  const seenPairs = new Set<string>();
  const rawLinks: RawLink[] = [];
  const activePeerPort = new Map<string, Entry>();
  for (const port of activeRecords) {
    if (port.kind !== 'port' || !port.refs.device || !adj.has(port.id)) continue;
    const aDev = byId.get(port.refs.device);
    if (!aDev || aDev.kind !== 'device') continue;
    const found = tracePortToFarDevice(port.id, byId, adj);
    if (!found || found.farDevice.kind !== 'device') continue;
    if (!found.planned) activePeerPort.set(port.id, found.farPort);
    const pairKey = [port.id, found.farPort.id].sort().join('<->');
    if (seenPairs.has(pairKey)) continue;
    seenPairs.add(pairKey);
    rawLinks.push({
      aDev, aPort: port, bDev: found.farDevice, bPort: found.farPort,
      hops: found.hops, cableId: found.cableId, planned: found.planned,
      speedMbps: negotiatedSpeed(port, found.farPort),
    });
  }

  // Count ports up/total per device (inferring link state from an active cabled peer when a port itself is unpolled)
  const portStats = new Map<string, { up: number; total: number }>();
  for (const port of activeRecords) {
    if (port.kind !== 'port' || !port.refs.device) continue;
    const stat = portStats.get(port.refs.device) ?? { up: 0, total: 0 };
    stat.total += 1;
    const linkInfo = effectivePortLink(port, activePeerPort.get(port.id), false);
    if (linkInfo.status === 'up') stat.up += 1;
    portStats.set(port.refs.device, stat);
  }

  // Compute BFS depth starting from router(s) so edges always orient top-down:
  // external (-1) -> modem/ONT (0) -> router (1) -> core switches (2) -> access switches/APs (3+)
  const depth = new Map<string, number>();
  const routers = devices.filter(d => d.data.role === 'router');
  const roots = routers.length ? routers : devices.slice(0, 1);
  const deviceAdj = new Map<string, string[]>();
  for (const item of rawLinks) {
    deviceAdj.set(item.aDev.id, [...(deviceAdj.get(item.aDev.id) ?? []), item.bDev.id]);
    deviceAdj.set(item.bDev.id, [...(deviceAdj.get(item.bDev.id) ?? []), item.aDev.id]);
  }
  for (const dev of devices) {
    const r = String(dev.data.role ?? '').toLowerCase();
    if (r === 'external') depth.set(dev.id, -1);
    else if (r === 'modem') depth.set(dev.id, 0);
  }
  const bfsQueue: string[] = [];
  for (const root of roots) {
    depth.set(root.id, 1);
    bfsQueue.push(root.id);
  }
  while (bfsQueue.length > 0) {
    const id = bfsQueue.shift()!;
    const d = depth.get(id)!;
    for (const next of deviceAdj.get(id) ?? []) {
      if (!depth.has(next)) {
        depth.set(next, d + 1);
        bfsQueue.push(next);
      }
    }
  }

  const nodes: MapNode[] = [];
  const edges: MapEdge[] = [];

  // Helper: trace from a router WAN interface's physical port through any modem(s) to an external network node
  function findPhysicalWanChain(routerId: string, iface: Entry | undefined): { external?: Entry; modem?: Entry } {
    if (!iface) return {};
    const osName = String(iface.data.os_name ?? iface.name ?? '').toLowerCase();
    const ifacePortId = iface.refs.port ?? '';
    const matchingLinks = rawLinks.filter(ln => {
      if (ln.aDev.id === routerId) {
        return ln.aPort.id === ifacePortId || ln.aPort.name.toLowerCase() === osName || String(ln.aPort.data.os_name ?? '').toLowerCase() === osName;
      }
      if (ln.bDev.id === routerId) {
        return ln.bPort.id === ifacePortId || ln.bPort.name.toLowerCase() === osName || String(ln.bPort.data.os_name ?? '').toLowerCase() === osName;
      }
      return false;
    });
    const seen = new Set<string>([routerId]);
    const queue: Entry[] = [];
    for (const ln of matchingLinks) {
      const peer = ln.aDev.id === routerId ? ln.bDev : ln.aDev;
      const pr = String(peer.data.role ?? '').toLowerCase();
      if (pr === 'modem' || pr === 'external') {
        seen.add(peer.id);
        queue.push(peer);
      }
    }
    let modem: Entry | undefined;
    let external: Entry | undefined;
    while (queue.length > 0) {
      const cur = queue.shift()!;
      const cr = String(cur.data.role ?? '').toLowerCase();
      if (cr === 'external' && !external) external = cur;
      if (cr === 'modem' && !modem) modem = cur;
      for (const nextId of deviceAdj.get(cur.id) ?? []) {
        if (seen.has(nextId)) continue;
        const nextDev = byId.get(nextId);
        if (!nextDev) continue;
        const nr = String(nextDev.data.role ?? '').toLowerCase();
        if (nr === 'modem' || nr === 'external') {
          seen.add(nextId);
          queue.push(nextDev);
        }
      }
    }
    return { external, modem };
  }

  // Group IPv4 + IPv6 egress by (device, interface) into one WAN summary per WAN interface.
  // If the router's physical WAN port is cabled to a documented `external` network, enrich that node directly;
  // if cabled to a `modem` without an `external` node behind it, attach the Internet WAN cloud to the modem.
  const egressEnrichmentByExternal = new Map<string, { families: string; ip: string; via: string }>();
  const egressGroups = new Map<string, Entry[]>();
  for (const eg of egressList) {
    const key = `${eg.refs.device ?? ''}|${eg.refs.interface ?? eg.id}`;
    egressGroups.set(key, [...(egressGroups.get(key) ?? []), eg]);
  }
  for (const [groupKey, group] of egressGroups) {
    const primary = group.find(g => g.data.family === 4) ?? group[0];
    const iface = byId.get(primary.refs.interface ?? '');
    const router = byId.get(primary.refs.device ?? '');
    const families = group.map(g => `IPv${g.data.family ?? 4}`).sort().join(' + ');
    const natIps = group.flatMap(g => Array.isArray(g.data.nat_addresses) ? g.data.nat_addresses : [])
      .filter((x): x is string => typeof x === 'string');
    const wanIps = group.flatMap(g => Array.isArray(g.data.wan_addresses) ? g.data.wan_addresses : [])
      .filter((x): x is string => typeof x === 'string');
    const pubIp = natIps[0] ?? wanIps[0] ?? '';

    const chain = router ? findPhysicalWanChain(router.id, iface) : {};
    if (chain.external) {
      egressEnrichmentByExternal.set(chain.external.id, {
        families,
        ip: pubIp,
        via: iface ? `via ${iface.name}` : 'WAN',
      });
      continue;
    }

    const nodeId = `wan:${groupKey}`;
    nodes.push({
      id: nodeId,
      recordId: primary.id,
      label: 'Internet WAN',
      role: families,
      category: 'egress',
      location: '',
      subtitle: pubIp || (iface ? String(iface.data.os_name ?? iface.name) : ''),
      meta: iface ? [`via ${iface.name}`] : [],
      linkState: 'up',
      width: 224,
      height: 102,
    });
    const attachTarget = chain.modem ?? router;
    if (attachTarget) {
      edges.push({
        id: `${nodeId}->${attachTarget.id}`,
        source: nodeId,
        target: attachTarget.id,
        recordId: primary.id,
        label: chain.modem ? 'ISP Fiber / WAN' : (iface ? `${iface.name} · WAN` : 'WAN'),
        tier: '1g',
      });
    }
  }

  for (const dev of devices) {
    const loc = byId.get(dev.location_id ?? dev.refs.location ?? '');
    const ip = deviceIp(dev, activeRecords);
    const stats = portStats.get(dev.id);
    const hostCount = hostCountByDevice.get(dev.id) ?? 0;
    const role = String(dev.data.role || 'device').toLowerCase();
    const wanInfo = egressEnrichmentByExternal.get(dev.id);
    const meta: string[] = [];
    if (wanInfo) {
      meta.push(wanInfo.families);
      meta.push(wanInfo.via);
    } else {
      if (stats && stats.total > 0 && role !== 'external') meta.push(`${stats.up}/${stats.total} ports up`);
      if (hostCount > 0) meta.push(`${hostCount} ${hostCount === 1 ? 'client' : 'clients'}`);
    }
    const roleBadge = role === 'external'
      ? 'REMOTE / ISP'
      : role === 'modem'
        ? 'MODEM / ONT'
        : role.toUpperCase();
    nodes.push({
      id: dev.id,
      recordId: dev.id,
      label: dev.name,
      role: roleBadge,
      category: ['router', 'switch', 'ap', 'modem', 'external'].includes(role) ? role : 'device',
      location: loc?.name ?? '',
      subtitle: wanInfo?.ip || ip || (role === 'external' ? String(dev.data.notes ?? '').slice(0, 28) : ''),
      meta,
      linkState: wanInfo ? 'up' : (parseLinkState(dev.data.status) === 'down' ? 'down' : stats && stats.up > 0 ? 'up' : ''),
      width: 224,
      height: 106,
    });
  }

  for (const item of rawLinks) {
    const dA = depth.get(item.aDev.id) ?? 99;
    const dB = depth.get(item.bDev.id) ?? 99;
    const flip = dB < dA || (dB === dA && item.bDev.name.localeCompare(item.aDev.name) < 0);
    const srcDev = flip ? item.bDev : item.aDev;
    const srcPort = flip ? item.bPort : item.aPort;
    const dstDev = flip ? item.aDev : item.bDev;
    const dstPort = flip ? item.aPort : item.bPort;
    const orderedHops = flip ? [...item.hops].reverse() : item.hops;
    const via = hopsLabel(orderedHops);
    const speed = formatSpeed(item.speedMbps);
    const portPair = `${shortPortName(srcPort)} ↔ ${shortPortName(dstPort)}`;
    const parts = [via ? `${shortPortName(srcPort)} → ${via} → ${shortPortName(dstPort)}` : portPair];
    if (speed) parts.push(speed);
    if (item.planned) parts.push('Planned');
    edges.push({
      id: item.cableId,
      source: srcDev.id,
      target: dstDev.id,
      recordId: item.cableId,
      label: parts.join(' · '),
      tier: speedTier(item.speedMbps, item.planned),
    });
  }

  if (options.showUnmappedLldp) {
    const knownDeviceNames = new Set(devices.map(d => d.name.toLowerCase()));
    const knownMacs = new Set(activeRecords.flatMap(r => [
      ...(Array.isArray(r.data.macs) ? r.data.macs : []),
      ...(Array.isArray(r.data.identified_macs) ? r.data.identified_macs : []),
    ]).map(m => String(m).toLowerCase()));
    for (const neighbor of activeRecords.filter(r => r.kind === 'neighbor')) {
      const normalizedRemote = String(neighbor.data.remote_port ?? '').trim().toLowerCase().replace(/\s+/g, ':');
      if (knownDeviceNames.has(neighbor.name.toLowerCase()) || knownMacs.has(normalizedRemote)) continue;
      const dev = byId.get(neighbor.refs.device ?? '');
      if (!dev) continue;
      nodes.push({
        id: neighbor.id,
        recordId: neighbor.id,
        label: neighbor.name,
        role: 'LLDP',
        category: 'neighbor',
        location: '',
        subtitle: String(neighbor.data.remote_port ?? '').trim(),
        meta: [`via p${neighbor.data.local_port_number ?? '?'}`],
        linkState: '',
        width: 210,
        height: 98,
      });
      edges.push({
        id: `${dev.id}->${neighbor.id}`,
        source: dev.id,
        target: neighbor.id,
        recordId: neighbor.id,
        label: `p${neighbor.data.local_port_number ?? '?'} · LLDP`,
        tier: 'lldp',
      });
    }
  }

  return { nodes, edges };
}

function firstReservationIp(hostId: string, reservations: Entry[]): string | null {
  const match = reservations.find(r => r.refs.host === hostId && Array.isArray(r.data.ips));
  if (match && Array.isArray(match.data.ips) && typeof match.data.ips[0] === 'string') {
    return match.data.ips[0];
  }
  return null;
}

export function buildSwitchPortViews(records: Entry[], links: Link[], sightings: Sighting[]): SwitchPortGroup[] {
  const activeRecords = records.filter(r => !r.data.retired);
  const byId = new Map(activeRecords.map(r => [r.id, r]));
  const adj = buildCableAdjacency(links, true);
  const placement = hostPlacement(activeRecords, links, sightings, true);
  const reservations = activeRecords.filter(r => r.kind === 'reservation');

  // Index attached hosts by target port/device id
  const hostsByTarget = new Map<string, HostAttachmentSummary[]>();
  for (const edge of placement.edges) {
    const host = byId.get(edge.source);
    if (!host) continue;
    const hostSightings = sightings.filter(s => s.host_id === host.id);
    const activeEvidence = hostSightings.flatMap(s => s.evidence).filter(e => e.active);
    const ip = activeEvidence.find(e => e.ip)?.ip
      ?? (typeof host.data.reference_ip === 'string' ? host.data.reference_ip : null)
      ?? (typeof host.data.ip === 'string' ? host.data.ip : null)
      ?? firstReservationIp(host.id, reservations);
    const macs = [...new Set([
      ...hostSightings.map(s => s.mac),
      ...(Array.isArray(host.data.macs) ? host.data.macs.map(String) : []),
      ...(Array.isArray(host.data.identified_macs) ? host.data.identified_macs.map(String) : []),
    ])];
    const target = byId.get(edge.target);
    const devId = target?.kind === 'device' ? target.id : target?.refs.device ?? null;
    const list = hostsByTarget.get(edge.target) ?? [];
    list.push({
      host,
      ip: ip ?? null,
      macs,
      active: activeEvidence.length > 0,
      via: edge.status,
      targetId: edge.target,
      targetLabel: target ? target.name : edge.target,
      deviceId: devId,
    });
    hostsByTarget.set(edge.target, list);
  }

  const switches = activeRecords
    .filter(r => r.kind === 'device' && ['switch', 'router', 'ap'].includes(String(r.data.role || '')))
    .sort((a, b) => {
      const order = { router: 0, switch: 1, ap: 2 } as Record<string, number>;
      return (order[String(a.data.role)] ?? 3) - (order[String(b.data.role)] ?? 3) || a.name.localeCompare(b.name);
    });

  const groups: SwitchPortGroup[] = [];
  for (const device of switches) {
    const devicePorts = activeRecords
      .filter(r => r.kind === 'port' && r.refs.device === device.id)
      .sort((a, b) => {
        const na = Number(a.data.port_number ?? (/\d+$/.exec(a.name)?.[0] ?? 9999));
        const nb = Number(b.data.port_number ?? (/\d+$/.exec(b.name)?.[0] ?? 9999));
        return na - nb || a.name.localeCompare(b.name);
      });
    const apClients = device.data.role === 'ap' ? (hostsByTarget.get(device.id) ?? []) : [];
    if (!devicePorts.length && !apClients.length) continue;

    const ports: SwitchPortItem[] = devicePorts.map(port => {
      const pvidRaw = Number(port.data.pvid);
      const pvid = Number.isInteger(pvidRaw) && pvidRaw > 0 ? pvidRaw : null;
      const untagged = Array.isArray(port.data.untagged) ? port.data.untagged.map(Number).filter(Number.isFinite) : [];
      const tagged = Array.isArray(port.data.tagged) ? port.data.tagged.map(Number).filter(Number.isFinite) : [];
      const found = tracePortToFarDevice(port.id, byId, adj);
      const { status, speedMbps, inferred } = effectivePortLink(port, found?.farPort, found?.planned ?? false);
      const uplinkTarget = found ? {
        device: found.farDevice,
        port: found.farPort,
        viaPanel: hopsLabel(found.hops) || undefined,
        cableId: found.cableId,
        planned: found.planned,
      } : null;
      const hosts = [...(hostsByTarget.get(port.id) ?? [])].sort((a, b) => a.host.name.localeCompare(b.host.name));
      return {
        port,
        portNumber: typeof port.data.port_number === 'number' ? port.data.port_number : (/^\d+$/.test(port.name) ? Number(port.name) : null),
        displayName: port.name,
        status,
        statusInferred: inferred,
        speedMbps,
        speedLabel: formatSpeed(speedMbps),
        pvid,
        untagged,
        tagged,
        uplinkTarget,
        hosts: device.data.role === 'ap' && devicePorts.length === 1 ? [...hosts, ...apClients] : hosts,
      };
    });

    const loc = byId.get(device.location_id ?? device.refs.location ?? '');
    groups.push({
      device,
      locationName: loc?.name ?? '',
      managementIp: deviceIp(device, activeRecords),
      upCount: ports.filter(p => p.status === 'up').length,
      totalCount: ports.length,
      ports,
    });
  }
  return groups;
}

export function buildPatchPanelViews(records: Entry[], links: Link[]): PatchPanelGroup[] {
  const activeRecords = records.filter(r => !r.data.retired);
  const byId = new Map(activeRecords.map(r => [r.id, r]));
  const adj = buildCableAdjacency(links, true);
  const panels = activeRecords.filter(r => r.kind === 'panel');

  return panels.map(panel => {
    const panelPorts = activeRecords.filter(r => r.kind === 'port' && r.refs.panel === panel.id);
    const frontPorts = panelPorts
      .filter(r => r.data.side === 'front' || !r.refs.pass_through)
      .sort((a, b) => compareValues(a.name, b.name));
    const rearByFront = new Map<string, Entry>();
    for (const p of panelPorts) {
      if (p.refs.pass_through) rearByFront.set(p.refs.pass_through, p);
    }

    const rows: PatchPanelRow[] = frontPorts.map(front => {
      const rear = rearByFront.get(front.id);
      let frontLink: PatchPanelRow['frontLink'] = null;
      for (const { to, link } of adj.get(front.id) ?? []) {
        if (link.relation !== 'cable') continue;
        const target = byId.get(to);
        const owner = target ? (byId.get(target.refs.device || target.refs.panel) ?? target) : undefined;
        const cable = byId.get(link.record_id);
        if (target && owner && cable) {
          frontLink = { device: owner, port: target, cable, planned: link.status === 'planned' };
          break;
        }
      }

      let jack: Entry | undefined;
      let rearCable: Entry | undefined;
      let farDevice: PatchPanelRow['farDevice'] = null;
      if (rear) {
        const visited = new Set<string>([front.id, rear.id]);
        const queue = [...(adj.get(rear.id) ?? [])];
        while (queue.length > 0) {
          const { to, link } = queue.shift()!;
          if (visited.has(to)) continue;
          visited.add(to);
          const node = byId.get(to);
          if (!node) continue;
          if (!rearCable && link.relation === 'cable') rearCable = byId.get(link.record_id);
          if (node.kind === 'jack' && (!jack || node.data.side !== 'rear')) jack = node;
          if (node.refs.device) {
            const dev = byId.get(node.refs.device);
            if (dev) farDevice = { device: dev, port: node, cable: byId.get(link.record_id) };
            break;
          }
          for (const next of adj.get(to) ?? []) {
            if (!visited.has(next.to)) queue.push(next);
          }
        }
      }

      return {
        portNumber: Number(front.name) || 0,
        label: String(front.data.label || jack?.name || ''),
        frontPort: front,
        rearPort: rear,
        frontLink,
        jack,
        farDevice,
        rearCable,
      };
    });

    const loc = byId.get(panel.location_id ?? panel.refs.location ?? '');
    return { panel, locationName: loc?.name ?? '', rows };
  });
}

export function buildLogicalArchitecture(
  records: Entry[],
  links: Link[],
  sightings: Sighting[],
): {
  nodes: MapNode[];
  edges: MapEdge[];
  segments: LogicalSegment[];
  unassignedHosts: Entry[];
} {
  const activeRecords = records.filter(r => !r.data.retired);
  const byId = new Map(activeRecords.map(r => [r.id, r]));
  const vlans = activeRecords.filter(r => r.kind === 'vlan');
  const networks = activeRecords.filter(r => r.kind === 'network');
  const interfaces = activeRecords.filter(r => r.kind === 'interface');
  const pools = activeRecords.filter(r => r.kind === 'pool');
  const ssids = activeRecords.filter(r => r.kind === 'ssid');
  const egressList = activeRecords.filter(r => r.kind === 'egress');
  const routers = activeRecords.filter(r => r.kind === 'device' && r.data.role === 'router');
  const router = routers[0];
  const reservations = activeRecords.filter(r => r.kind === 'reservation');

  const logicalPlacement = hostPlacement(activeRecords, links, sightings, false);
  const physicalPlacementResult = hostPlacement(activeRecords, links, sightings, true);
  const physicalTargetByHost = new Map<string, { label: string; targetId: string }>();
  for (const edge of physicalPlacementResult.edges) {
    const target = byId.get(edge.target);
    if (!target) continue;
    const owner = target.refs.device ? byId.get(target.refs.device) : undefined;
    const label = owner ? `${owner.name} ${shortPortName(target)}` : target.name;
    physicalTargetByHost.set(edge.source, { label, targetId: target.id });
  }

  // Track which switches carry each VLAN tag
  const switchesByVlan = new Map<number, Set<string>>();
  for (const port of activeRecords) {
    if (port.kind !== 'port' || !port.refs.device) continue;
    const dev = byId.get(port.refs.device);
    if (!dev || dev.data.role !== 'switch') continue;
    const tags = new Set<number>();
    const pvid = Number(port.data.pvid);
    if (Number.isInteger(pvid) && pvid > 0) tags.add(pvid);
    if (Array.isArray(port.data.untagged)) port.data.untagged.forEach(t => tags.add(Number(t)));
    if (Array.isArray(port.data.tagged)) port.data.tagged.forEach(t => tags.add(Number(t)));
    for (const tag of tags) {
      const set = switchesByVlan.get(tag) ?? new Set<string>();
      set.add(dev.name);
      switchesByVlan.set(tag, set);
    }
  }

  const wanInterfaceIds = new Set(egressList.map(e => e.refs.interface).filter(Boolean));
  const usedNetworks = new Set<string>();
  const segments: LogicalSegment[] = [];

  const makeHostList = (netIds: Set<string>) => {
    const map = new Map<string, LogicalSegment['hosts'][number]>();
    for (const edge of logicalPlacement.edges) {
      if (!netIds.has(edge.target)) continue;
      const host = byId.get(edge.source);
      if (!host || map.has(host.id)) continue;
      const hostSightings = sightings.filter(s => s.host_id === host.id);
      const activeEv = hostSightings.flatMap(s => s.evidence).filter(e => e.active);
      const ip = activeEv.find(e => e.ip)?.ip
        ?? (typeof host.data.reference_ip === 'string' ? host.data.reference_ip : null)
        ?? (typeof host.data.ip === 'string' ? host.data.ip : null)
        ?? firstReservationIp(host.id, reservations);
      const mac = hostSightings[0]?.mac
        ?? (Array.isArray(host.data.macs) ? String(host.data.macs[0] ?? '') : '')
        ?? (Array.isArray(host.data.identified_macs) ? String(host.data.identified_macs[0] ?? '') : '');
      const phys = physicalTargetByHost.get(host.id);
      map.set(host.id, {
        host,
        ip: ip ?? null,
        mac: mac || null,
        active: activeEv.length > 0,
        reason: edge.status,
        physicalLabel: phys?.label ?? null,
        physicalTargetId: phys?.targetId ?? null,
      });
    }
    return [...map.values()].sort((a, b) => compareValues(a.ip ?? a.host.name, b.ip ?? b.host.name));
  };

  // 1. One merged segment per VLAN
  for (const vlan of [...vlans].sort((a, b) => Number(a.data.tag ?? 0) - Number(b.data.tag ?? 0))) {
    const tag = Number(vlan.data.tag);
    const vlanNets = networks.filter(n => n.refs.vlan === vlan.id && !wanInterfaceIds.has(n.refs.gateway_interface));
    vlanNets.forEach(n => usedNetworks.add(n.id));
    const ifaceIds = new Set([
      ...interfaces.filter(i => i.refs.vlan === vlan.id).map(i => i.id),
      ...vlanNets.map(n => n.refs.gateway_interface).filter(Boolean),
    ]);
    const segIfaces = interfaces.filter(i => ifaceIds.has(i.id));
    const ifaceNames = new Set(segIfaces.map(i => String(i.data.os_name ?? i.name)));
    const segPools = pools.filter(p => typeof p.data.interface === 'string' && ifaceNames.has(p.data.interface));
    const segSsids = ssids.filter(s => s.refs.vlan === vlan.id);
    const cidrs = [...new Set(vlanNets.map(n => String(n.data.cidr ?? n.name)).filter(Boolean))].sort(compareValues);
    const gateways = [...new Set(vlanNets.map(n => String(n.data.gateway ?? n.data.documented_gateway ?? '')).filter(Boolean))];
    const hosts = makeHostList(new Set(vlanNets.map(n => n.id)));
    segments.push({
      id: `seg:${vlan.id}`,
      recordId: vlan.id,
      title: `VLAN ${tag} · ${vlan.name}`,
      subtitle: cidrs.join(', ') || 'No subnet',
      vlanTag: Number.isFinite(tag) ? tag : null,
      vlan,
      interfaces: segIfaces,
      networks: vlanNets,
      pools: segPools,
      ssids: segSsids,
      cidrs,
      gateways,
      hosts,
      activeHostCount: hosts.filter(h => h.active).length,
      switchNames: [...(switchesByVlan.get(tag) ?? [])].sort(),
    });
  }

  // 2. Non-VLAN routed networks (e.g., WireGuard wg0, Legacy phone subnet) — exclude WAN subnets (shown on WAN card)
  for (const net of networks) {
    if (usedNetworks.has(net.id) || wanInterfaceIds.has(net.refs.gateway_interface)) continue;
    const iface = byId.get(net.refs.gateway_interface ?? '');
    const cidrs = [String(net.data.cidr ?? net.name)];
    const hosts = makeHostList(new Set([net.id]));
    segments.push({
      id: `seg:${net.id}`,
      recordId: net.id,
      title: iface ? `${net.name === cidrs[0] ? iface.name : net.name}` : net.name,
      subtitle: cidrs[0],
      vlanTag: null,
      interfaces: iface ? [iface] : [],
      networks: [net],
      pools: [],
      ssids: [],
      cidrs,
      gateways: net.data.gateway ? [String(net.data.gateway)] : [],
      hosts,
      activeHostCount: hosts.filter(h => h.active).length,
      switchNames: [],
    });
  }

  // Build crisp top-down Logical graph: WAN -> Router -> Merged Segment Cards
  const nodes: MapNode[] = [];
  const edges: MapEdge[] = [];

  if (egressList.length > 0) {
    const primary = egressList.find(e => e.data.family === 4) ?? egressList[0];
    const wanIface = byId.get(primary.refs.interface ?? '');
    const wanNets = networks.filter(n => wanInterfaceIds.has(n.refs.gateway_interface)).map(n => String(n.data.cidr ?? n.name));
    const natIps = egressList.flatMap(g => Array.isArray(g.data.nat_addresses) ? g.data.nat_addresses : [])
      .filter((x): x is string => typeof x === 'string');
    nodes.push({
      id: 'logical:wan',
      recordId: primary.id,
      label: 'Internet WAN',
      role: egressList.map(e => `IPv${e.data.family ?? 4}`).sort().join(' + '),
      category: 'egress',
      location: '',
      subtitle: natIps[0] ?? wanNets[0] ?? '',
      meta: wanIface ? [`${wanIface.name} · ${primary.data.nat_status ?? 'NAT'}`] : [],
      linkState: 'up',
      width: 230,
      height: 102,
    });
    if (router) {
      edges.push({
        id: 'logical:wan->router',
        source: 'logical:wan',
        target: router.id,
        recordId: primary.id,
        label: wanIface ? `${wanIface.name} · NAT` : 'WAN',
        tier: 'logical',
      });
    }
  }

  if (router) {
    nodes.push({
      id: router.id,
      recordId: router.id,
      label: router.name,
      role: 'ROUTER / GATEWAY',
      category: 'router',
      location: byId.get(router.location_id ?? '')?.name ?? '',
      subtitle: deviceIp(router, activeRecords) ?? '',
      meta: [`${segments.length} segments`],
      linkState: 'up',
      width: 230,
      height: 104,
    });
  }

  for (const seg of segments) {
    const meta: string[] = [];
    meta.push(`${seg.hosts.length} ${seg.hosts.length === 1 ? 'host' : 'hosts'}${seg.activeHostCount ? ` (${seg.activeHostCount} active)` : ''}`);
    if (seg.switchNames.length) meta.push(`${seg.switchNames.length} ${seg.switchNames.length === 1 ? 'switch' : 'switches'}`);
    if (seg.ssids.length) meta.push(seg.ssids.map(s => s.name).join(', '));
    nodes.push({
      id: seg.id,
      recordId: seg.recordId,
      label: seg.vlan ? seg.vlan.name : seg.title,
      role: seg.vlanTag != null ? `VLAN ${seg.vlanTag}` : 'ROUTED',
      category: seg.vlan ? 'vlan' : 'network',
      location: seg.interfaces[0]?.name ?? '',
      subtitle: seg.subtitle,
      meta,
      linkState: seg.activeHostCount > 0 ? 'up' : '',
      vlanTag: seg.vlanTag ?? undefined,
      width: 224,
      height: 108,
    });
    if (router && seg.interfaces.length > 0) {
      edges.push({
        id: `${router.id}->${seg.id}`,
        source: router.id,
        target: seg.id,
        recordId: seg.interfaces[0].id,
        label: seg.interfaces.map(i => i.name).join(', '),
        tier: 'logical',
      });
    }
  }

  return {
    nodes,
    edges,
    segments,
    unassignedHosts: logicalPlacement.unplaced,
  };
}

export function buildVlanSwitchMatrix(records: Entry[]): {
  switches: Entry[];
  rows: VlanMatrixRow[];
} {
  const activeRecords = records.filter(r => !r.data.retired);
  const switches = activeRecords
    .filter(r => r.kind === 'device' && r.data.role === 'switch')
    .sort((a, b) => a.name.localeCompare(b.name));
  const vlans = activeRecords.filter(r => r.kind === 'vlan');
  const networks = activeRecords.filter(r => r.kind === 'network');

  const tagSet = new Set<number>(vlans.map(v => Number(v.data.tag)).filter(Number.isFinite));
  const portsBySwitch = new Map<string, Entry[]>();
  for (const port of activeRecords) {
    if (port.kind !== 'port' || !port.refs.device) continue;
    const list = portsBySwitch.get(port.refs.device) ?? [];
    list.push(port);
    portsBySwitch.set(port.refs.device, list);
    const pvid = Number(port.data.pvid);
    if (Number.isInteger(pvid) && pvid > 0) tagSet.add(pvid);
    if (Array.isArray(port.data.untagged)) port.data.untagged.forEach(t => tagSet.add(Number(t)));
    if (Array.isArray(port.data.tagged)) port.data.tagged.forEach(t => tagSet.add(Number(t)));
  }

  const rows: VlanMatrixRow[] = [...tagSet].sort((a, b) => a - b).map(tag => {
    const vlan = vlans.find(v => Number(v.data.tag) === tag);
    const cidrs = networks
      .filter(n => n.refs.vlan === `vlan:${tag}`)
      .map(n => String(n.data.cidr ?? n.name))
      .sort(compareValues);
    const bySwitch = new Map<string, VlanMatrixSwitch>();

    for (const sw of switches) {
      const ports = (portsBySwitch.get(sw.id) ?? []).sort((a, b) => compareValues(a.data.port_number ?? a.name, b.data.port_number ?? b.name));
      const untagged: Array<{ port: Entry; label: string }> = [];
      const tagged: Array<{ port: Entry; label: string }> = [];
      for (const port of ports) {
        const uList = Array.isArray(port.data.untagged) ? port.data.untagged.map(Number) : [];
        const tList = Array.isArray(port.data.tagged) ? port.data.tagged.map(Number) : [];
        const pvid = Number(port.data.pvid);
        if (uList.includes(tag) || (!uList.length && pvid === tag)) {
          untagged.push({ port, label: shortPortName(port) });
        } else if (tList.includes(tag)) {
          tagged.push({ port, label: shortPortName(port) });
        }
      }
      bySwitch.set(sw.id, { device: sw, untagged, tagged });
    }

    return {
      tag,
      name: vlan?.name ?? `VLAN ${tag}`,
      vlanId: vlan?.id ?? null,
      cidrs,
      bySwitch,
    };
  });

  return { switches, rows };
}

export type UnidentifiedHostLocation = {
  label: string;
  recordId: string | null;
  kind: 'wifi' | 'wired' | 'ap-uplink' | 'trunk' | 'wan';
  active: boolean;
};

export type UnidentifiedHostSource = {
  key: string;
  label: string;
  active: boolean;
  title: string;
};

export type UnidentifiedHostRow = {
  sighting: Sighting;
  active: boolean;
  hostname: string | null;
  hintNote: string | null;
  vendor: string | null;
  locallyAdministered: boolean;
  ips: string[];
  ipsActive: boolean;
  vlans: Array<{ tag: number; name: string | null }>;
  locations: UnidentifiedHostLocation[];
  sources: UnidentifiedHostSource[];
  lastSeen: string;
};

const SOURCE_META: Record<string, { label: string; title: string }> = {
  wifi: { label: 'Wi-Fi', title: 'Wireless client association reported by Wi-Fi controller' },
  lease: { label: 'DHCP', title: 'DHCP lease assigned by OPNsense' },
  arp: { label: 'ARP', title: 'IPv4 neighbor seen in router ARP table' },
  ndp: { label: 'IPv6 NDP', title: 'IPv6 neighbor seen in router NDP table' },
  fdb: { label: 'Switch MAC', title: 'MAC address learned in switch forwarding table (FDB)' },
};

function isLocallyAdministeredMac(mac: string): boolean {
  const first = Number.parseInt(mac.replace(/[^0-9a-f]/gi, '').slice(0, 2), 16);
  return Number.isFinite(first) && (first & 0x02) !== 0;
}

export function summarizeUnidentifiedSightings(
  sightings: Sighting[],
  records: Entry[],
  links: Link[],
): UnidentifiedHostRow[] {
  const activeRecords = records.filter(r => !r.data.retired);
  const byId = new Map(activeRecords.map(r => [r.id, r]));
  const adj = buildCableAdjacency(links, false);

  // Classify switch ports into leaf-AP uplinks vs inter-switch/router trunks (same logic as physicalPlacement)
  const deviceCablePeers = new Map<string, Set<string>>();
  const portTrace = new Map<string, ReturnType<typeof tracePortToFarDevice>>();
  for (const port of activeRecords) {
    if (port.kind !== 'port' || !port.refs.device || !adj.has(port.id)) continue;
    const found = tracePortToFarDevice(port.id, byId, adj);
    if (found) {
      portTrace.set(port.id, found);
      const peers = deviceCablePeers.get(port.refs.device) ?? new Set<string>();
      peers.add(found.farDevice.id);
      deviceCablePeers.set(port.refs.device, peers);
    }
  }
  const trunkPorts = new Set<string>();
  const leafApByPort = new Map<string, Entry>();
  for (const [portId, found] of portTrace) {
    if (!found) continue;
    const far = found.farDevice;
    const farPeers = deviceCablePeers.get(far.id)?.size ?? 0;
    if (far.kind === 'device' && far.data.role === 'ap' && farPeers <= 1) {
      leafApByPort.set(portId, far);
    } else {
      trunkPorts.add(portId);
    }
  }

  // Index VLAN names, gateway IPs, and WAN/ISP next-hop IPs for helpful hints
  const vlanNameByTag = new Map<number, string>();
  const gatewayIps = new Set<string>();
  const wanIps = new Set<string>();
  const wanNextHops = new Set<string>();
  for (const r of activeRecords) {
    if (r.kind === 'vlan' && r.data.tag != null) {
      vlanNameByTag.set(Number(r.data.tag), r.name);
    }
    if (r.kind === 'network') {
      const gw = r.data.gateway ?? r.data.documented_gateway;
      if (typeof gw === 'string' && gw) gatewayIps.add(gw.replace(/.*\(|\).*/g, '').trim());
    }
    if (r.kind === 'egress') {
      if (typeof r.data.next_hop === 'string' && r.data.next_hop) wanNextHops.add(r.data.next_hop);
      for (const field of ['wan_addresses', 'nat_addresses'] as const) {
        const list = r.data[field];
        if (Array.isArray(list)) {
          for (const ip of list) if (typeof ip === 'string' && ip) wanIps.add(ip);
        }
      }
    }
  }

  const cleanHostHint = (raw: string | null | undefined): string | null => {
    const val = (raw ?? '').trim();
    if (!val || val === '*' || val === '?' || val === 'unknown') return null;
    return val;
  };

  const formatPortLabel = (portId: string): string => {
    const port = byId.get(portId);
    if (!port) return portId;
    const dev = port.refs.device ? byId.get(port.refs.device) : undefined;
    return dev ? `${dev.name} · ${shortPortName(port)}` : port.name;
  };

  return sightings
    .filter(s => !s.host_id)
    .map(sighting => {
      const evs = sighting.evidence;
      const activeEvs = evs.filter(e => e.active);
      const isActive = activeEvs.length > 0;

      // Best hostname hint: prefer active lease/DHCP, then any active name, then historical lease/any
      const hostname =
        activeEvs.filter(e => e.method === 'lease').map(e => cleanHostHint(e.name)).find(Boolean)
        ?? activeEvs.map(e => cleanHostHint(e.name)).find(Boolean)
        ?? evs.filter(e => e.method === 'lease').map(e => cleanHostHint(e.name)).find(Boolean)
        ?? evs.map(e => cleanHostHint(e.name)).find(Boolean)
        ?? null;

      // Deduplicated IPs (prefer active IPs; fall back to historical if inactive)
      const activeIpSet = new Set(activeEvs.map(e => e.ip).filter((x): x is string => Boolean(x)));
      const allIpSet = new Set(evs.map(e => e.ip).filter((x): x is string => Boolean(x)));
      const ipsActive = activeIpSet.size > 0;
      const ips = [...(ipsActive ? activeIpSet : allIpSet)].sort(compareValues);

      // Helpful hint when unnamed
      let hintNote: string | null = null;
      if (!hostname) {
        if (ips.some(ip => wanNextHops.has(ip))) hintNote = 'ISP / WAN upstream gateway';
        else if (ips.some(ip => wanIps.has(ip))) hintNote = 'Router WAN interface';
        else if (ips.some(ip => gatewayIps.has(ip))) hintNote = 'Router / VLAN gateway';
      }

      // Deduplicated VLANs (prefer active VLANs; fall back to historical)
      const activeVlanSet = new Set(activeEvs.map(e => e.vlan).filter((v): v is number => v != null));
      const allVlanSet = new Set(evs.map(e => e.vlan).filter((v): v is number => v != null));
      const vlans = [...(activeVlanSet.size ? activeVlanSet : allVlanSet)]
        .sort((a, b) => a - b)
        .map(tag => ({ tag, name: vlanNameByTag.get(tag) ?? null }));

      // Physical locations: prefer Wi-Fi > access switch ports > leaf AP uplinks > trunk uplinks > WAN interface
      const wifiMap = new Map<string, UnidentifiedHostLocation>();
      const wiredMap = new Map<string, UnidentifiedHostLocation>();
      const apUplinkMap = new Map<string, UnidentifiedHostLocation>();
      const trunkMap = new Map<string, UnidentifiedHostLocation>();

      const inspectEvs = isActive ? activeEvs : evs;
      for (const ev of inspectEvs) {
        if (!ev.attachment) continue;
        const target = byId.get(ev.attachment);
        if (!target) continue;
        if (ev.method === 'wifi' && target.kind === 'device') {
          wifiMap.set(target.id, {
            label: `Wi-Fi · ${target.name}`,
            recordId: target.id,
            kind: 'wifi',
            active: ev.active,
          });
        } else if (ev.method === 'fdb' && target.kind === 'port') {
          const leafAp = leafApByPort.get(target.id);
          if (leafAp) {
            apUplinkMap.set(leafAp.id, {
              label: `via ${leafAp.name}`,
              recordId: leafAp.id,
              kind: 'ap-uplink',
              active: ev.active,
            });
          } else if (!trunkPorts.has(target.id)) {
            wiredMap.set(target.id, {
              label: formatPortLabel(target.id),
              recordId: target.id,
              kind: 'wired',
              active: ev.active,
            });
          } else {
            trunkMap.set(target.id, {
              label: `${formatPortLabel(target.id)} (uplink)`,
              recordId: target.id,
              kind: 'trunk',
              active: ev.active,
            });
          }
        }
      }

      let locations: UnidentifiedHostLocation[];
      if (wifiMap.size) locations = [...wifiMap.values()];
      else if (wiredMap.size) locations = [...wiredMap.values()];
      else if (apUplinkMap.size) locations = [...apUplinkMap.values()];
      else if (trunkMap.size) locations = [...trunkMap.values()].slice(0, 2);
      else if (ips.some(ip => ip.includes('%') || wanIps.has(ip) || wanNextHops.has(ip))) {
        const ifaceMatch = ips.map(ip => /%([a-z0-9._-]+)/i.exec(ip)?.[1]).find(Boolean);
        locations = [{
          label: ifaceMatch ? `Router (${ifaceMatch})` : 'Router WAN',
          recordId: null,
          kind: 'wan',
          active: isActive,
        }];
      } else {
        locations = [];
      }

      // Deduplicated human-readable observation sources
      const sourceMap = new Map<string, UnidentifiedHostSource>();
      for (const ev of evs) {
        const meta = SOURCE_META[ev.method] ?? { label: ev.method.toUpperCase(), title: ev.dataset };
        const existing = sourceMap.get(ev.method);
        if (!existing || (ev.active && !existing.active)) {
          sourceMap.set(ev.method, {
            key: ev.method,
            label: meta.label,
            active: ev.active,
            title: meta.title,
          });
        }
      }

      return {
        sighting,
        active: isActive,
        hostname,
        hintNote,
        vendor: sighting.vendor ?? null,
        locallyAdministered: sighting.locally_administered ?? isLocallyAdministeredMac(sighting.mac),
        ips,
        ipsActive,
        vlans,
        locations,
        sources: [...sourceMap.values()].sort((a, b) => Number(b.active) - Number(a.active) || a.label.localeCompare(b.label)),
        lastSeen: sighting.last_seen,
      };
    });
}
