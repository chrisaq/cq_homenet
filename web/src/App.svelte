<script lang="ts">
  import { onMount, tick } from 'svelte';
  import Graph from './Graph.svelte';
  import Imports from './Imports.svelte';
  import FloorPlanView from './components/floorplan/FloorPlanView.svelte';
  import InventoryTable from './components/InventoryTable.svelte';
  import type { FloorPlanSnapshot } from './siteplan/schema.ts';
  import OpnsenseHostModal, { type OpnsenseHostDraft } from './components/OpnsenseHostModal.svelte';
  import PatchPanelView from './components/PatchPanelView.svelte';
  import PortVlanModal, { type PortVlanDraft } from './components/PortVlanModal.svelte';
  import RecordDrawer from './components/RecordDrawer.svelte';
  import RecordEditor from './components/RecordEditor.svelte';
  import SourcesView from './components/SourcesView.svelte';
  import SwitchPortsView from './components/SwitchPortsView.svelte';
  import UnidentifiedHostsView from './components/UnidentifiedHostsView.svelte';
  import VlanHostsView from './components/VlanHostsView.svelte';
  import VlanMatrixView from './components/VlanMatrixView.svelte';
  import {
    buildLogicalArchitecture, buildPatchPanelViews, buildPhysicalBackbone,
    buildSwitchPortViews, buildVlanSwitchMatrix, summarizeUnidentifiedSightings, vlanColor,
    type SwitchPortGroup, type SwitchPortItem, type UnidentifiedHostRow,
  } from './topology';
  import {
    api, ApiError, date, display, PHYSICAL_KINDS, statusTone, title,
    type Entry, type PushCapabilities, type PushSwitchCapability, type RecordItem, type Sighting, type Snapshot, type Viewer,
  } from './api';

  const sections = [
    { id: 'physical', label: 'Physical topology', icon: 'network', kinds: ['device', 'panel', 'port', 'cable', 'jack', 'location', 'neighbor'] },
    { id: 'floorplan', label: 'Floor plan', icon: 'floorplan', kinds: [] as string[] },
    { id: 'logical', label: 'Logical topology', icon: 'layers', kinds: ['vlan', 'network', 'interface', 'ssid', 'egress'] },
    { id: 'inventory', label: 'Hosts & addresses', icon: 'hosts', kinds: ['host', 'device', 'pool', 'reservation', 'lease', 'dns'] },
    { id: 'unknown', label: 'Unidentified hosts', icon: 'unknown', kinds: [] as string[] },
    { id: 'firewall', label: 'Firewall', icon: 'shield', kinds: ['rule', 'alias'] },
    { id: 'sources', label: 'Data sources', icon: 'sources', kinds: [] as string[] },
    { id: 'imports', label: 'Imports & exports', icon: 'imports', kinds: [] as string[] },
  ];

  type PhysicalTab = 'backbone' | 'switches' | 'panel';
  type LogicalTab = 'map' | 'hosts' | 'matrix';

  const glyphs: Record<string, string> = {
    network: 'M12 3v5m-7 5V8h14v5M3 13h4v5H3zm7 0h4v5h-4zm7 0h4v5h-4z',
    floorplan: 'M3 4h18v16H3V4Zm0 8h9m0-8v16m0-6h9',
    layers: 'm12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5m-18 4 9 5 9-5',
    hosts: 'M4 5h16v11H4zM9 20h6m-3-4v4',
    unknown: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-1 .4-1 1-1 2m0 3h.01',
    shield: 'M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11Zm-3-10 2 2 4-4',
    sources: 'M4 7h16m-16 5h16m-16 5h16M7 5v4m10 1v4m-7 1v4',
    imports: 'M12 3v12m0 0-4-4m4 4 4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2',
  };

  let viewer = $state<Viewer | null>(null);
  let snapshot = $state<Snapshot | null>(null);
  let floorplan = $state<FloorPlanSnapshot | null>(null);
  let pushCaps = $state<PushCapabilities | null>(null);
  let opnsenseDraft = $state<OpnsenseHostDraft | null>(null);
  let portVlanDraft = $state<PortVlanDraft | null>(null);
  let floorplanFocusId = $state<string | null>(null);
  let checking = $state(true);
  let section = $state(sections[0]);
  let physicalTab = $state<PhysicalTab>('backbone');
  let logicalTab = $state<LogicalTab>('map');
  let showUnmappedLldp = $state(false);
  let activeSegmentId = $state<string | null>(null);
  let selected = $state<string | null>(null);
  let historyStack = $state<string[]>([]);
  let username = $state('');
  let password = $state('');
  let error = $state('');
  let notice = $state('');
  let draft: RecordItem | null = $state(null);
  let claim: Sighting | null = $state(null);
  let claimHost = $state('');
  let claimName = $state('');
  let firewallImport = $state(false);
  let importText = $state('');
  let focusRequest = $state(0);
  let drawerEl: HTMLElement | undefined = $state();

  const all = $derived.by(() => snapshot?.records ?? []);
  const byId = $derived(new Map(all.map(item => [item.id, item])));
  const current = $derived(selected ? byId.get(selected) : undefined);
  const unknown = $derived.by(() => snapshot?.sightings.filter(item => !item.host_id) ?? []);
  const links = $derived.by(() => snapshot?.topology.edges ?? []);
  const mapRecords = $derived.by(() => snapshot?.topology.nodes ?? []);
  const sightings = $derived.by(() => snapshot?.sightings ?? []);
  const unknownSummary = $derived.by(() => summarizeUnidentifiedSightings(sightings, mapRecords, links));
  const egress = $derived(mapRecords.filter(row => row.kind === 'egress'));
  const egressSource = $derived.by(() => snapshot?.sources.find(source => source.id === 'opnsense:egress'));
  const issues = $derived.by(() => snapshot?.sources.filter(source => ['error', 'unsupported', 'stale', 'partial'].includes(source.status)) ?? []);
  const drawerOpen = $derived(Boolean(current || draft || claim || firewallImport));

  // Structured topology view models
  const backbone = $derived.by(() => buildPhysicalBackbone(mapRecords, links, sightings, { showUnmappedLldp }));
  const switchGroups = $derived.by(() => buildSwitchPortViews(mapRecords, links, sightings));
  const patchPanels = $derived.by(() => buildPatchPanelViews(mapRecords, links));
  const logicalArch = $derived.by(() => buildLogicalArchitecture(mapRecords, links, sightings));
  const vlanMatrix = $derived.by(() => buildVlanSwitchMatrix(mapRecords));
  const activeSegment = $derived(logicalArch.segments.find(s => s.id === activeSegmentId || s.recordId === activeSegmentId) ?? null);

  const natLabels: Record<string, string> = {
    disabled: 'Outbound NAT disabled', unresolved: 'Some NAT targets could not be resolved',
    multiple: 'Multiple NAT targets', not_applicable: 'IPv6 routing', undefined: 'NAT address not defined',
  };

  function currentSubTab(sectionId: string): string {
    if (sectionId === 'physical') return physicalTab;
    if (sectionId === 'logical') return logicalTab;
    return '';
  }

  function syncHash(nextSectionId: string, nextSelected: string | null, subTab = currentSubTab(nextSectionId)) {
    const query = nextSelected ? `?selected=${encodeURIComponent(nextSelected)}` : '';
    const sub = subTab ? `/${subTab}` : '';
    const target = `#/${nextSectionId}${sub}${query}`;
    if (window.location.hash !== target) {
      window.history.pushState(null, '', target);
    }
  }

  function readHash() {
    const raw = window.location.hash.replace(/^#\/?/, '');
    const [path, queryString] = raw.split('?');
    const [secId, sub] = path.split('/');
    const found = sections.find(item => item.id === secId);
    if (found && (found.id !== 'imports' || viewer?.role === 'admin')) {
      section = found;
    }
    if (secId === 'physical' && (sub === 'backbone' || sub === 'switches' || sub === 'panel')) {
      physicalTab = sub;
    }
    if (secId === 'logical' && (sub === 'map' || sub === 'hosts' || sub === 'matrix')) {
      logicalTab = sub;
    }
    const params = new URLSearchParams(queryString || '');
    const nextSelected = params.get('selected');
    selected = nextSelected || null;
    draft = null;
    claim = null;
    firewallImport = false;
  }

  async function reload() {
    try {
      const [overviewData, floorplanData, capsData] = await Promise.all([
        api<Snapshot>('/overview'),
        api<FloorPlanSnapshot>('/floorplan').catch(() => null),
        api<PushCapabilities>('/push/capabilities').catch(() => null),
      ]);
      snapshot = overviewData;
      floorplan = floorplanData;
      pushCaps = capsData;
    } catch (exception) {
      if (exception instanceof ApiError && exception.status === 401) viewer = null;
      throw exception;
    }
  }

  async function run(action: () => Promise<void>) {
    error = '';
    notice = '';
    try { await action(); }
    catch (exception) { error = exception instanceof Error ? exception.message : 'Request failed'; }
  }

  function closeDrawer() {
    selected = null;
    historyStack = [];
    draft = null;
    claim = null;
    firewallImport = false;
    error = '';
    syncHash(section.id, null);
  }

  function navigate(value: typeof section, keepSelected = false) {
    section = value;
    error = '';
    notice = '';
    if (!keepSelected) {
      selected = null;
      historyStack = [];
    }
    draft = null;
    claim = null;
    firewallImport = false;
    syncHash(value.id, keepSelected ? selected : null);
  }

  function setPhysicalTab(tab: PhysicalTab) {
    physicalTab = tab;
    syncHash('physical', selected, tab);
  }

  function setLogicalTab(tab: LogicalTab) {
    logicalTab = tab;
    syncHash('logical', selected, tab);
  }

  function open(id: string) {
    if (!byId.has(id)) return;
    if (selected && selected !== id) {
      historyStack = [...historyStack.slice(-19), selected];
    }
    selected = id;
    draft = null;
    claim = null;
    firewallImport = false;
    error = '';
    syncHash(section.id, id);
    void tick().then(() => drawerEl?.focus({ preventScroll: true }));
  }

  function goBack() {
    const prev = historyStack.at(-1);
    if (!prev) return;
    historyStack = historyStack.slice(0, -1);
    selected = prev;
    syncHash(section.id, prev);
  }

  function beginEdit(existing?: Entry) {
    const data = existing ? structuredClone($state.snapshot(existing.data)) : {};
    const refs = existing ? structuredClone($state.snapshot(existing.refs)) : {};
    if (existing && (PHYSICAL_KINDS as readonly string[]).includes(existing.kind)) delete refs.location;
    if (existing && existing.dataset !== 'local' && ['device', 'port', 'interface'].includes(existing.kind)) {
      delete data.status;
      delete data.speed_mbps;
    }
    draft = { id: existing?.id ?? '', name: existing?.name ?? '', kind: existing?.kind ?? 'device', data, refs };
    claim = null;
    firewallImport = false;
    error = '';
    selected = existing?.id ?? null;
    void tick().then(() => drawerEl?.focus({ preventScroll: true }));
  }

  function beginClaim(item: Sighting) {
    claim = item;
    claimHost = item.candidates.length === 1 ? item.candidates[0] : '';
    claimName = item.evidence
      .map(row => (row.name ?? '').trim())
      .find(n => n && n !== '*' && n !== '?') ?? '';
    draft = null;
    firewallImport = false;
    error = '';
    void tick().then(() => drawerEl?.focus({ preventScroll: true }));
  }

  function openRegisterOpnsenseFromSighting(row: UnidentifiedHostRow) {
    const cleanName = (row.hostname ?? '')
      .toLowerCase()
      .replace(/[^a-z0-9-]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 63);
    const firstVlan = row.vlans[0]?.tag;
    const matchedNet = firstVlan != null
      ? all.find(r => r.kind === 'network' && !r.data.retired && r.refs.vlan === `vlan:${firstVlan}` && typeof r.data.cidr === 'string' && r.data.cidr.includes('.'))
      : undefined;
    const observedIpv4 = row.ips.find(x => x.includes('.')) ?? null;
    opnsenseDraft = {
      action: 'create',
      host: cleanName,
      domain: pushCaps?.default_domain ?? 'int.kotelett.no',
      ip: matchedNet ? '' : (observedIpv4 ?? ''),
      hwaddr: row.sighting.mac,
      descr: row.vendor ? `${row.hostname || 'Host'} (${row.vendor})` : (row.hostname ?? ''),
      initialNetworkId: matchedNet?.id,
      observedIp: observedIpv4,
      vendor: row.vendor,
      locallyAdministered: row.locallyAdministered,
    };
  }

  function openNewOpnsenseHost() {
    opnsenseDraft = {
      action: 'create',
      host: '',
      domain: pushCaps?.default_domain ?? 'int.kotelett.no',
      ip: '',
      hwaddr: '',
      descr: '',
    };
  }

  function openEditOpnsenseRecord(rec: Entry, action: 'update' | 'delete') {
    const uuid = rec.id.includes(':') ? rec.id.slice(rec.id.indexOf(':') + 1) : rec.id;
    const pairedDns = rec.kind === 'dns' ? rec : byId.get(`dns:${uuid}`);
    const pairedRes = rec.kind === 'reservation' ? rec : byId.get(`reservation:${uuid}`);
    const ips = Array.isArray(pairedRes?.data.ips)
      ? pairedRes!.data.ips.join(',')
      : Array.isArray(pairedDns?.data.ips)
        ? pairedDns!.data.ips.join(',')
        : '';
    const macs = Array.isArray(pairedRes?.data.macs) ? pairedRes!.data.macs.join(',') : '';
    opnsenseDraft = {
      action,
      uuid,
      host: String(pairedDns?.data.hostname ?? rec.name ?? ''),
      domain: String(pairedDns?.data.domain ?? pushCaps?.default_domain ?? 'int.kotelett.no'),
      ip: ips,
      hwaddr: macs,
      descr: String(rec.data.notes ?? rec.data.descr ?? ''),
    };
  }

  function openPortVlanFromSwitch(group: SwitchPortGroup, port: SwitchPortItem, cap: PushSwitchCapability) {
    if (port.portNumber == null) return;
    portVlanDraft = {
      device: cap.device,
      deviceName: group.device.name,
      portNumber: port.portNumber,
      portName: port.displayName,
      pvid: port.pvid,
      untagged: port.untagged,
      tagged: port.tagged,
      capability: cap,
    };
  }

  function openPortVlanFromRecord(port: Entry, cap: PushSwitchCapability) {
    const num = typeof port.data.port_number === 'number'
      ? port.data.port_number
      : Number(/\d+$/.exec(port.name)?.[0] ?? 0);
    if (!Number.isInteger(num) || num < 1) return;
    const dev = port.refs.device ? byId.get(port.refs.device) : undefined;
    const pvidRaw = Number(port.data.pvid);
    portVlanDraft = {
      device: cap.device,
      deviceName: dev?.name ?? cap.device,
      portNumber: num,
      portName: port.name,
      pvid: Number.isInteger(pvidRaw) && pvidRaw > 0 ? pvidRaw : null,
      untagged: Array.isArray(port.data.untagged) ? port.data.untagged.map(Number).filter(Number.isFinite) : [],
      tagged: Array.isArray(port.data.tagged) ? port.data.tagged.map(Number).filter(Number.isFinite) : [],
      capability: cap,
    };
  }

  function showHostOnMap(mode: 'physical' | 'logical', id: string) {
    const targetSection = sections.find(s => s.id === mode) ?? sections[0];
    if (mode === 'physical') physicalTab = 'switches';
    else logicalTab = 'hosts';
    selected = id;
    navigate(targetSection, true);
  }

  function showOnFloorPlan(id: string) {
    const targetSection = sections.find(s => s.id === 'floorplan') ?? sections[0];
    floorplanFocusId = id;
    navigate(targetSection, false);
  }

  onMount(() => {
    const onHashChange = () => readHash();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && drawerOpen) closeDrawer();
    };
    window.addEventListener('hashchange', onHashChange);
    window.addEventListener('keydown', onKeyDown);

    void run(async () => {
      try {
        viewer = await api<Viewer>('/session');
        await reload();
        readHash();
      } catch (exception) {
        if (!(exception instanceof ApiError && exception.status === 401)) throw exception;
      } finally {
        checking = false;
      }
    });

    const timer = window.setInterval(() => {
      if (viewer && !document.hidden && !draft && !claim && !firewallImport) {
        void reload().catch(exception => { error = exception instanceof Error ? exception.message : 'Refresh failed'; });
      }
    }, 60_000);

    return () => {
      window.removeEventListener('hashchange', onHashChange);
      window.removeEventListener('keydown', onKeyDown);
      window.clearInterval(timer);
    };
  });
</script>

{#snippet icon(name: string)}
  <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d={glyphs[name] || glyphs.network}/></svg>
{/snippet}

{#if checking}
  <main class="login"><div class="login-card">Loading network inventory…</div></main>
{:else if !viewer}
  <main class="login">
    <form class="login-card" onsubmit={event => { event.preventDefault(); void run(async () => {
      viewer = await api<Viewer>('/session', 'POST', { username, password }); password = ''; await reload(); readHash();
    }); }}>
      <div class="brand-mark">{@render icon('network')}</div>
      <h1>Homelab Network</h1>
      <label>Username<input bind:value={username} autocomplete="username" required></label>
      <label>Password<input type="password" bind:value={password} autocomplete="current-password" required></label>
      {#if error}<p class="error" role="alert">{error}</p>{/if}
      <button type="submit" class="primary">Sign in</button>
    </form>
  </main>
{:else}
  <div class="shell">
    <aside class="rail">
      <div class="brand"><div class="brand-mark">{@render icon('network')}</div><span>Homelab<span class="brand-sub">Network inventory</span></span></div>
      <nav aria-label="Network views">
        {#each sections.filter(item => item.id !== 'imports' || viewer?.role === 'admin') as item (item.id)}
          <button type="button" class:active={section.id === item.id} onclick={() => navigate(item)} aria-current={section.id === item.id ? 'page' : undefined}>
            {@render icon(item.icon)}<span>{item.label}</span>
            {#if item.id === 'unknown' && unknown.length}<i>{unknown.length}</i>{/if}
          </button>
        {/each}
      </nav>
      <div class="rail-foot">
        <a href="/api/v1/docs" target="_blank" rel="noreferrer">API documentation</a>
        <span>{viewer.username}</span>
        <button type="button" onclick={() => run(async () => {
          await api('/session', 'DELETE'); viewer = null; snapshot = null; navigate(sections[0]);
        })}>Sign out</button>
      </div>
    </aside>

    <main class="workspace">
      <header class="topline">
        <span class="topline-title">{section.label}
          {#if snapshot?.as_of}<span class="muted topline-asof">Updated {date(snapshot.as_of)}</span>{/if}
        </span>
        <div>
          {#if issues.length}
            <button type="button" class="health status-warn" onclick={() => navigate(sections.find(s => s.id === 'sources') ?? sections[0])}>
              {issues.length} source {issues.length === 1 ? 'issue' : 'issues'}
            </button>
          {/if}
          <button type="button" class="light" onclick={() => run(reload)}>Refresh</button>
        </div>
      </header>

      <div class="page">
        <div class="heading">
          <div>
            <h1>{section.label}</h1>
            <p>
              {#if section.id === 'physical'}Device backbone, per-switch port faceplates, and patch-panel cabling.
              {:else if section.id === 'floorplan'}Metric architectural floor plan across outdoor garden, buildings, multi-story levels, and co-located devices.
              {:else if section.id === 'logical'}VLAN segments, subnets, host assignments, and switch trunk coverage.
              {:else if section.id === 'unknown'}Review clients seen on the network and assign an identity.
              {:else if section.id === 'firewall'}Inspect ordered rules, alias definitions, and collection coverage.
              {:else if section.id === 'imports'}Review source captures and move inventory between installations.
              {:else if section.id === 'sources'}Review collection status and last successful updates.
              {:else}Find devices, DHCP leases, reservations, and DNS records.{/if}
            </p>
          </div>
          <div class="heading-actions">
            {#if viewer.role === 'admin' && (section.id === 'inventory' || section.id === 'unknown')}
              <button
                type="button"
                class="primary"
                disabled={!pushCaps?.opnsense_dnsmasq}
                title={pushCaps?.opnsense_dnsmasq ? 'Create a host override / DHCP static reservation directly on OPNsense Dnsmasq' : 'Configure OPNsense write credentials (homenet-writer) to enable pushing hosts'}
                onclick={openNewOpnsenseHost}
              >+ Add OPNsense host</button>
            {/if}
            {#if viewer.role === 'admin' && ['physical', 'inventory', 'logical'].includes(section.id)}
              <button type="button" class={section.id === 'inventory' ? 'light' : 'primary'} onclick={() => beginEdit()}>Add inventory</button>
            {/if}
            {#if viewer.role === 'admin' && section.id === 'firewall'}
              <button type="button" class="primary" onclick={() => { firewallImport = true; importText = ''; draft = null; claim = null; error = ''; }}>Import snapshot</button>
            {/if}
          </div>
        </div>

        {#if error && !drawerOpen}<p class="error" role="alert">{error}</p>{/if}
        {#if notice}<p class="notice" role="status">{notice}</p>{/if}

        {#if section.id === 'physical'}
          <div class="subtabs" role="tablist" aria-label="Physical topology views">
            <button type="button" role="tab" aria-selected={physicalTab === 'backbone'} class:active={physicalTab === 'backbone'} onclick={() => setPhysicalTab('backbone')}>
              Backbone map <span class="tab-count">{backbone.nodes.length}</span>
            </button>
            <button type="button" role="tab" aria-selected={physicalTab === 'switches'} class:active={physicalTab === 'switches'} onclick={() => setPhysicalTab('switches')}>
              Switches &amp; ports <span class="tab-count">{switchGroups.length}</span>
            </button>
            <button type="button" role="tab" aria-selected={physicalTab === 'panel'} class:active={physicalTab === 'panel'} onclick={() => setPhysicalTab('panel')}>
              Patch panel <span class="tab-count">{patchPanels.reduce((n, p) => n + p.rows.length, 0)}</span>
            </button>
          </div>

          {#if physicalTab === 'backbone'}
            <section class="card map">
              <header>
                <h2>Device backbone</h2>
                <span class="legend">
                  <b class="spd-10g"></b> 10G
                  <b class="spd-multi"></b> 2.5–5G
                  <b class="spd-1g"></b> 1G
                  <b class="spd-100m"></b> 100M
                  <b class="planned"></b> Planned
                </span>
                <div class="filters">
                  <label><input type="checkbox" bind:checked={showUnmappedLldp}> Show unmapped LLDP</label>
                </div>
              </header>
              <Graph
                mapNodes={backbone.nodes}
                mapEdges={backbone.edges}
                layoutId="physical-backbone"
                {selected}
                select={id => open(id)}
                {focusRequest}
              />
            </section>
          {:else if physicalTab === 'switches'}
            <div class="subview-wrap">
              <SwitchPortsView
                groups={switchGroups}
                {all}
                {byId}
                {links}
                {viewer}
                selectedId={selected}
                switchPushCaps={pushCaps?.switches ?? []}
                onOpen={open}
                onEditPortVlan={openPortVlanFromSwitch}
                onReload={reload}
                onRun={run}
                onNotice={msg => { notice = msg; }}
              />
            </div>
          {:else}
            <div class="subview-wrap">
              <PatchPanelView
                panels={patchPanels}
                {all}
                {byId}
                {links}
                {viewer}
                selectedId={selected}
                onOpen={open}
                onReload={reload}
                onRun={run}
                onNotice={msg => { notice = msg; }}
              />
            </div>
          {/if}
        {/if}

        {#if section.id === 'logical'}
          <div class="subtabs" role="tablist" aria-label="Logical topology views">
            <button type="button" role="tab" aria-selected={logicalTab === 'map'} class:active={logicalTab === 'map'} onclick={() => setLogicalTab('map')}>
              VLAN &amp; subnet map <span class="tab-count">{logicalArch.segments.length}</span>
            </button>
            <button type="button" role="tab" aria-selected={logicalTab === 'hosts'} class:active={logicalTab === 'hosts'} onclick={() => setLogicalTab('hosts')}>
              Hosts by VLAN <span class="tab-count">{logicalArch.segments.reduce((n, s) => n + s.hosts.length, 0)}</span>
            </button>
            <button type="button" role="tab" aria-selected={logicalTab === 'matrix'} class:active={logicalTab === 'matrix'} onclick={() => setLogicalTab('matrix')}>
              VLAN × Switch matrix <span class="tab-count">{vlanMatrix.rows.length}</span>
            </button>
          </div>

          {#if logicalTab === 'map'}
            <section class="card map">
              <header>
                <h2>VLAN and routed segment map</h2>
                <div class="filters">
                  {#if viewer.role === 'admin'}
                    <button type="button" class="text-button" onclick={() => {
                      const manual = all.find(row => row.kind === 'egress' && row.dataset === 'local')
                        ?? all.flatMap(row => row.alternatives).find(alt => alt.kind === 'egress' && (alt as Entry).dataset === 'local') as Entry | undefined;
                      beginEdit(manual);
                      if (draft && !manual) {
                        draft.kind = 'egress';
                        draft.name = 'Internet · Manual IPv4';
                        draft.data = { nat_addresses: [] };
                      }
                    }}>Manual Internet egress</button>
                  {/if}
                </div>
              </header>
              {#if egress.length}
                <div class="coverage">
                  {#each egress as path (path.id)}
                    <span>
                      <button type="button" class="text-button" onclick={() => open(path.id)}>{path.name}</button> ·
                      {#if path.dataset === 'local'}Manual · {/if}{natLabels[String(path.data.nat_status)] || 'Outbound NAT'}
                      {#if Array.isArray(path.data.nat_addresses) && path.data.nat_addresses.length} · {display(path.data.nat_addresses)}{/if}
                    </span>
                  {/each}
                  {#if egressSource && egressSource.status !== 'ok'}<span>OPNsense egress: {egressSource.status}</span>{/if}
                </div>
              {:else}
                <div class="coverage">
                  <span>Internet egress {egressSource?.status === 'ok' && egressSource.collected_at ? 'has no published default route' : 'is unavailable'}.</span>
                </div>
              {/if}
              <Graph
                mapNodes={logicalArch.nodes}
                mapEdges={logicalArch.edges}
                layoutId="logical-map"
                {selected}
                select={(recordId, nodeId) => {
                  if (nodeId?.startsWith('seg:')) activeSegmentId = nodeId;
                  open(recordId);
                }}
                {focusRequest}
              />
              {#if activeSegment}
                <div class="segment-strip">
                  <div class="segment-strip-head">
                    <div>
                      <span class="vlan-chip" style="border-color:{vlanColor(activeSegment.vlanTag)};color:{vlanColor(activeSegment.vlanTag)}">
                        {activeSegment.title}
                      </span>
                      <span class="mono muted">{activeSegment.subtitle}</span>
                      {#if activeSegment.switchNames.length}
                        <span class="muted">· Switches: {activeSegment.switchNames.join(', ')}</span>
                      {/if}
                    </div>
                    <button type="button" class="text-button" onclick={() => setLogicalTab('hosts')}>View all hosts by VLAN →</button>
                  </div>
                  <div class="segment-hosts">
                    {#each activeSegment.hosts as item (item.host.id)}
                      <button type="button" class="host-chip" onclick={() => open(item.host.id)}>
                        <span class="node-dot dot-{item.active ? 'up' : 'down'}"></span>
                        <span>{item.host.name}</span>
                        {#if item.ip}<span class="mono muted">{item.ip}</span>{/if}
                        {#if item.physicalLabel}<span class="attach-mini">{item.physicalLabel}</span>{/if}
                      </button>
                    {:else}
                      <span class="muted">No hosts assigned to this segment.</span>
                    {/each}
                  </div>
                </div>
              {/if}
            </section>
          {:else if logicalTab === 'hosts'}
            <div class="subview-wrap">
              <VlanHostsView segments={logicalArch.segments} unassignedHosts={logicalArch.unassignedHosts} selectedId={selected} onOpen={open} />
            </div>
          {:else}
            <div class="subview-wrap">
              <VlanMatrixView switches={vlanMatrix.switches} rows={vlanMatrix.rows} onOpen={open} />
            </div>
          {/if}
        {/if}

        {#if section.id === 'floorplan'}
          <FloorPlanView
            {floorplan}
            {all}
            {byId}
            {links}
            {viewer}
            focusRecordId={floorplanFocusId}
            onOpenRecord={open}
            onReloadAll={reload}
            onRun={run}
            onNotice={msg => { notice = msg; }}
          />
        {:else if section.id === 'imports'}
          <Imports records={all} onpublished={reload} />
        {:else if section.kinds.length}
          {#if section.id === 'firewall'}
            <div class="coverage">
              {#each snapshot?.sources.filter(source => /rules|aliases|snapshot:opnsense-firewall/.test(source.id)) ?? [] as source (source.id)}
                <span><strong>{source.id}</strong> <em class="tag status-{statusTone(source.status)}">{source.status}</em> · {date(source.collected_at)}</span>
              {:else}
                <span>Firewall rule coverage is unavailable until collection or import.</span>
              {/each}
            </div>
          {/if}
          <InventoryTable sectionId={section.id} kinds={section.kinds} {all} {byId} onOpen={open} />
        {:else if section.id === 'unknown'}
          <UnidentifiedHostsView
            rows={unknownSummary}
            {byId}
            {viewer}
            opnsenseWriteEnabled={Boolean(pushCaps?.opnsense_dnsmasq)}
            onIdentify={beginClaim}
            onRegisterOpnsense={openRegisterOpnsenseFromSighting}
            onOpen={open}
          />
        {:else}
          <SourcesView sources={snapshot?.sources ?? []} {viewer} onRun={run} />
        {/if}
      </div>
    </main>

    {#if drawerOpen}
      <aside class="drawer" bind:this={drawerEl} tabindex="-1" aria-label="Record details">
        <header>
          <div>
            <span class="muted">{draft ? 'Inventory editor' : claim ? 'Host identity' : firewallImport ? 'Firewall snapshot' : title(current?.kind ?? '')}</span>
            <h2>{draft ? (draft.name || 'New record') : claim ? claim.mac : firewallImport ? 'Import coverage' : current?.name}</h2>
          </div>
          <button type="button" class="close" aria-label="Close details" onclick={closeDrawer}>×</button>
        </header>
        {#if error}<p class="error" role="alert">{error}</p>{/if}

        {#if draft}
          {#key draft.id || 'new'}
            <RecordEditor
              initial={draft} {all} {byId} onRun={run}
              onCancel={() => { draft = null; error = ''; }}
              onSaved={async id => {
                draft = null;
                await reload();
                selected = id;
                syncHash(section.id, id);
                notice = 'Inventory saved.';
              }}
            />
          {/key}
        {:else if claim}
          <div class="claim-meta">
            {#if claim.vendor}
              <span>Producer: <strong>{claim.vendor}</strong></span>
            {:else if claim.locally_administered}
              <span class="tag status-warn">Randomized / Private MAC</span>
            {/if}
          </div>
          <form onsubmit={event => { event.preventDefault(); void run(async () => {
            if (!claim) return;
            await api('/sightings/' + claim.id + '/identify', 'POST', { host_id: claimHost || null, name: claimName || null });
            claim = null; await reload(); notice = 'Host identified.';
          }); }}>
            <label>Link to existing host or device
              <select bind:value={claimHost}>
                <option value="">Create a new host</option>
                {#each all.filter(row => ['host', 'device'].includes(row.kind) && !row.data.retired).sort((a, b) => a.name.localeCompare(b.name)) as row (row.id)}
                  <option value={row.id}>{row.name} ({title(row.kind)})</option>
                {/each}
              </select>
            </label>
            {#if !claimHost}<label>Host name<input bind:value={claimName} required></label>{/if}
            <button class="primary" type="submit">Save identity</button>
          </form>
        {:else if firewallImport}
          <form onsubmit={event => { event.preventDefault(); void run(async () => {
            await api('/import/firewall', 'POST', JSON.parse(importText));
            navigate(sections.find(s => s.id === 'imports') ?? sections[0]);
            await reload();
            notice = 'Firewall snapshot staged for review.';
          }); }}>
            <label>Dated rules and aliases JSON<textarea rows="12" bind:value={importText} required></textarea></label>
            <button class="primary" type="submit">Import snapshot</button>
          </form>
        {:else if current}
          <RecordDrawer
            {current} {all} {byId} {links} {sightings} {viewer} {pushCaps}
            canGoBack={historyStack.length > 0}
            onBack={goBack} onOpen={open} onEdit={beginEdit}
            onEditOpnsenseHost={openEditOpnsenseRecord}
            onEditPortVlanRecord={openPortVlanFromRecord}
            onReload={reload} onRun={run} onNotice={msg => { notice = msg; }}
            onShowOnMap={showHostOnMap}
            onShowOnFloorPlan={showOnFloorPlan}
            onDeleted={async () => { closeDrawer(); await reload(); notice = 'Record deleted.'; }}
          />
        {/if}
      </aside>
    {/if}

    {#if opnsenseDraft}
      <OpnsenseHostModal
        draft={opnsenseDraft}
        {all}
        defaultDomain={pushCaps?.default_domain ?? 'int.kotelett.no'}
        onClose={() => { opnsenseDraft = null; }}
        onApplied={async msg => {
          await reload();
          notice = msg;
        }}
      />
    {/if}

    {#if portVlanDraft}
      <PortVlanModal
        draft={portVlanDraft}
        {all}
        onClose={() => { portVlanDraft = null; }}
        onApplied={async msg => {
          await reload();
          notice = msg;
        }}
      />
    {/if}
  </div>
{/if}
