<script lang="ts">
  import { api, labelOf, type Entry, type Link, type PushSwitchCapability, type Viewer } from '../api';
  import { vlanColor, type SwitchPortGroup, type SwitchPortItem } from '../topology';

  let {
    groups, all, byId, links, viewer, selectedId, switchPushCaps = [], onOpen, onEditPortVlan, onReload, onRun, onNotice,
  }: {
    groups: SwitchPortGroup[];
    all: Entry[];
    byId: Map<string, Entry>;
    links: Link[];
    viewer: Viewer;
    selectedId: string | null;
    switchPushCaps?: PushSwitchCapability[];
    onOpen: (id: string) => void;
    onEditPortVlan?: (group: SwitchPortGroup, port: SwitchPortItem, cap: PushSwitchCapability) => void;
    onReload: () => Promise<void>;
    onRun: (action: () => Promise<void>) => Promise<void>;
    onNotice: (message: string) => void;
  } = $props();

  const pushCapByDevice = $derived(new Map(switchPushCaps.map(c => [c.record_id, c])));

  let selectedSwitch = $state('');
  let activeOnly = $state(true);
  let filter = $state('');

  let editingPortId = $state<string | null>(null);
  let editingReplace = $state(false);
  let targetQuery = $state('');
  let targetEndpointId = $state('');
  let cableStatus = $state<'documented' | 'planned'>('documented');

  const isAdmin = $derived(viewer.role === 'admin');
  const visibleGroups = $derived(groups.filter(g => !selectedSwitch || g.device.id === selectedSwitch));

  const directCableByPort = $derived.by(() => {
    const map = new Map<string, { cable: Entry; otherId: string }>();
    for (const ln of links) {
      if (ln.relation !== 'cable' || ln.status === 'planned') continue;
      const cable = byId.get(ln.record_id);
      if (!cable) continue;
      if (!map.has(ln.source)) map.set(ln.source, { cable, otherId: ln.target });
      if (!map.has(ln.target)) map.set(ln.target, { cable, otherId: ln.source });
    }
    return map;
  });

  const occupiedEndpoints = $derived.by(() => {
    const set = new Set<string>();
    for (const ln of links) {
      if (ln.relation !== 'cable' || ln.status === 'planned') continue;
      set.add(ln.source);
      set.add(ln.target);
    }
    return set;
  });

  const allEndpoints = $derived(
    all
      .filter(item => ['port', 'jack'].includes(item.kind) && !item.data.retired)
      .sort((a, b) => labelOf(byId, a.id).localeCompare(labelOf(byId, b.id), undefined, { numeric: true })),
  );

  const filteredTargets = $derived.by(() => {
    if (!editingPortId) return [];
    const q = targetQuery.trim().toLowerCase();
    return allEndpoints.filter(ep => {
      if (ep.id === editingPortId) return false;
      if (!q) return true;
      return `${labelOf(byId, ep.id)} ${ep.id}`.toLowerCase().includes(q);
    });
  });

  function openConnect(portId: string, replace: boolean) {
    if (editingPortId === portId && editingReplace === replace) {
      editingPortId = null;
      return;
    }
    editingPortId = portId;
    editingReplace = replace;
    targetQuery = '';
    targetEndpointId = replace ? (directCableByPort.get(portId)?.otherId ?? '') : '';
    cableStatus = 'documented';
  }

  async function saveConnection(event: SubmitEvent, portLabel: string) {
    event.preventDefault();
    if (!editingPortId || !targetEndpointId) return;
    const epA = editingPortId;
    const epB = targetEndpointId;
    const replace = editingReplace;
    const status = cableStatus;
    await onRun(async () => {
      await api('/cables/connect', 'POST', {
        endpoint_a: epA,
        endpoint_b: epB,
        status,
        replace,
      });
      editingPortId = null;
      targetEndpointId = '';
      targetQuery = '';
      await onReload();
      onNotice(`Connected ${portLabel}.`);
    });
  }

  async function disconnectCable(cable: Entry, portLabel: string) {
    if (!confirm(`Disconnect cable "${cable.name}"?`)) return;
    await onRun(async () => {
      await api('/inventory/' + encodeURIComponent(cable.id), 'DELETE');
      await onReload();
      onNotice(`Disconnected ${portLabel}.`);
    });
  }

  function portVisible(port: SwitchPortItem): boolean {
    const direct = directCableByPort.get(port.port.id);
    if (activeOnly && port.status === 'down' && !port.uplinkTarget && !port.hosts.length && !direct && editingPortId !== port.port.id) {
      return false;
    }
    if (!filter.trim()) return true;
    const q = filter.trim().toLowerCase();
    return port.displayName.toLowerCase().includes(q)
      || (port.uplinkTarget?.device.name.toLowerCase().includes(q) ?? false)
      || (port.uplinkTarget?.viaPanel?.toLowerCase().includes(q) ?? false)
      || (direct ? labelOf(byId, direct.otherId).toLowerCase().includes(q) : false)
      || port.hosts.some(h => h.host.name.toLowerCase().includes(q) || (h.ip?.includes(q) ?? false))
      || (port.pvid != null && `vlan ${port.pvid}`.includes(q));
  }

  function speedClass(port: SwitchPortItem): string {
    if (port.status === 'down') return 'port-down';
    if (port.status !== 'up') return 'port-unknown';
    if ((port.speedMbps ?? 0) >= 10000) return 'port-10g';
    if ((port.speedMbps ?? 0) >= 2500) return 'port-multi';
    return 'port-up';
  }
</script>

<div class="subview-toolbar">
  <div class="pill-group" role="tablist" aria-label="Filter by switch">
    <button type="button" class="pill" class:active={!selectedSwitch} onclick={() => { selectedSwitch = ''; }}>
      All devices ({groups.length})
    </button>
    {#each groups as group (group.device.id)}
      <button type="button" class="pill" class:active={selectedSwitch === group.device.id} onclick={() => { selectedSwitch = group.device.id; }}>
        {group.device.name} <span class="muted">{group.upCount}/{group.totalCount}</span>
      </button>
    {/each}
  </div>
  <div class="filters">
    <input aria-label="Filter ports and hosts" placeholder="Filter host, IP, port, VLAN…" bind:value={filter}>
    <label><input type="checkbox" bind:checked={activeOnly}> Active &amp; connected only</label>
  </div>
</div>

<div class="switch-grid">
  {#each visibleGroups as group (group.device.id)}
    {@const shownPorts = group.ports.filter(portVisible)}
    {@const pushCap = pushCapByDevice.get(group.device.id)}
    <section class="card switch-card" class:highlight={selectedId === group.device.id}>
      <header>
        <div>
          <h3>
            <button type="button" class="text-button" onclick={() => onOpen(group.device.id)}>{group.device.name}</button>
            <span class="tag">{String(group.device.data.role || 'device')}</span>
            {#if group.locationName}<span class="tag">{group.locationName}</span>{/if}
          </h3>
          {#if group.managementIp}<span class="mono muted">{group.managementIp}</span>{/if}
        </div>
        <span class="tag status-{group.upCount > 0 ? 'ok' : 'neutral'}">{group.upCount} / {group.totalCount} ports up</span>
      </header>

      <div class="faceplate" aria-label="{group.device.name} port faceplate">
        {#each group.ports as port (port.port.id)}
          <button
            type="button"
            class="port-tile {speedClass(port)}"
            class:is-uplink={Boolean(port.uplinkTarget || directCableByPort.has(port.port.id))}
            class:is-chosen={selectedId === port.port.id}
            title="{port.displayName}: {port.status}{port.speedLabel ? ' · ' + port.speedLabel : ''}{port.statusInferred && port.uplinkTarget ? ' (from peer ' + port.uplinkTarget.device.name + ')' : ''}{port.uplinkTarget ? ' → ' + port.uplinkTarget.device.name : ''}"
            onclick={() => onOpen(port.port.id)}
          >
            <span class="port-num">{port.portNumber ?? port.displayName}</span>
            <span class="port-sub">{port.speedLabel || (port.status === 'up' ? 'up' : port.status === 'down' ? '—' : '?')}</span>
          </button>
        {/each}
      </div>

      <div class="scroll">
        <table>
          <thead>
            <tr><th>Port</th><th>Link</th><th>VLANs</th><th>Connected device / hosts</th>{#if isAdmin}<th>Cable</th>{/if}</tr>
          </thead>
          <tbody>
            {#each shownPorts as port (port.port.id)}
              {@const direct = directCableByPort.get(port.port.id)}
              {@const portLabel = `${group.device.name} · ${port.displayName}`}
              <tr class:row-highlight={selectedId === port.port.id || port.hosts.some(h => h.host.id === selectedId)}>
                <td><button type="button" class="text-button mono" onclick={() => onOpen(port.port.id)}>{port.displayName}</button></td>
                <td>
                  <span
                    class="tag status-{port.status === 'up' ? 'ok' : port.status === 'down' ? 'error' : 'neutral'}"
                    title={port.statusInferred && port.uplinkTarget ? `Observed from peer ${port.uplinkTarget.device.name}${port.uplinkTarget.port ? ' (' + port.uplinkTarget.port.name + ')' : ''}` : undefined}
                  >
                    {port.status === 'up' ? (port.speedLabel || 'Up') : port.status}
                  </span>
                </td>
                <td>
                  <div class="vlan-chips">
                    {#if port.pvid != null}
                      <span class="vlan-chip" style="border-color:{vlanColor(port.pvid)};color:{vlanColor(port.pvid)}">PVID {port.pvid}</span>
                    {/if}
                    {#each port.untagged.filter(v => v !== port.pvid) as tag (tag)}
                      <span class="vlan-chip" style="border-color:{vlanColor(tag)};color:{vlanColor(tag)}">U:{tag}</span>
                    {/each}
                    {#if port.tagged.length > 0}
                      <span class="vlan-chip muted" title="Tagged: {port.tagged.join(', ')}">
                        T: {port.tagged.length <= 4 ? port.tagged.join(', ') : `${port.tagged.length} VLANs`}
                      </span>
                    {/if}
                    {#if port.pvid == null && !port.untagged.length && !port.tagged.length}<span class="muted">—</span>{/if}
                    {#if isAdmin && pushCap && port.portNumber != null && onEditPortVlan}
                      <button
                        type="button"
                        class="lane-mini-btn"
                        title="Push VLAN changes to {group.device.name} port {port.displayName}"
                        onclick={() => onEditPortVlan(group, port, pushCap)}
                      >✎</button>
                    {/if}
                  </div>
                </td>
                <td>
                  <div class="port-targets">
                    {#if port.uplinkTarget}
                      <span class="uplink-chip" class:is-planned={port.uplinkTarget.planned}>
                        → <button type="button" class="text-button" onclick={() => onOpen(port.uplinkTarget!.device.id)}>{port.uplinkTarget.device.name}</button>
                        {#if port.uplinkTarget.port}<span class="muted">({port.uplinkTarget.port.name})</span>{/if}
                        {#if port.uplinkTarget.viaPanel}<span class="muted">via {port.uplinkTarget.viaPanel}</span>{/if}
                      </span>
                    {:else if direct}
                      <span class="uplink-chip">
                        → <button type="button" class="text-button" onclick={() => onOpen(direct.otherId)}>{labelOf(byId, direct.otherId)}</button>
                      </span>
                    {/if}
                    {#each port.hosts as item (item.host.id)}
                      <button type="button" class="host-chip" class:is-chosen={selectedId === item.host.id} onclick={() => onOpen(item.host.id)}>
                        <span class="node-dot dot-{item.active ? 'up' : 'down'}"></span>
                        <span>{item.host.name}</span>
                        {#if item.ip}<span class="mono muted">{item.ip}</span>{/if}
                      </button>
                    {/each}
                    {#if !port.uplinkTarget && !direct && !port.hosts.length}
                      <span class="muted">No observed device</span>
                    {/if}
                  </div>
                </td>
                {#if isAdmin}
                  <td class="port-cable-cell">
                    {#if direct}
                      <div class="lane-cell-row">
                        <button
                          type="button"
                          class="lane-mini-btn"
                          title="Change cable connection"
                          onclick={() => openConnect(port.port.id, true)}
                        >✎</button>
                        <button
                          type="button"
                          class="lane-mini-btn danger"
                          title="Disconnect cable"
                          onclick={() => disconnectCable(direct.cable, portLabel)}
                        >×</button>
                      </div>
                    {:else}
                      <button
                        type="button"
                        class="text-button"
                        onclick={() => openConnect(port.port.id, false)}
                      >
                        + Connect
                      </button>
                    {/if}
                  </td>
                {/if}
              </tr>
              {#if isAdmin && editingPortId === port.port.id}
                <tr class="port-connect-row">
                  <td colspan="5">
                    <form class="lane-connect-bar" onsubmit={e => saveConnection(e, portLabel)}>
                      <strong class="lane-connect-title">{editingReplace ? 'Change' : 'Connect'} {portLabel}:</strong>
                      <input
                        type="search"
                        class="lane-connect-filter"
                        placeholder="Filter ports or jacks…"
                        bind:value={targetQuery}
                      />
                      <select bind:value={targetEndpointId} required>
                        <option value="">Choose a port or jack ({filteredTargets.length})…</option>
                        {#each filteredTargets as ep (ep.id)}
                          <option value={ep.id}>
                            {labelOf(byId, ep.id)}{occupiedEndpoints.has(ep.id) ? ' (cabled)' : ''}
                          </option>
                        {/each}
                      </select>
                      <select bind:value={cableStatus} aria-label="Cable status">
                        <option value="documented">Documented</option>
                        <option value="planned">Planned</option>
                      </select>
                      <button type="submit" class="primary" disabled={!targetEndpointId}>Save</button>
                      <button type="button" class="light" onclick={() => { editingPortId = null; }}>Cancel</button>
                    </form>
                  </td>
                </tr>
              {/if}
            {:else}
              <tr><td colspan={isAdmin ? 5 : 4} class="empty">No ports match the current filter.</td></tr>
            {/each}
          </tbody>
        </table>
      </div>
    </section>
  {:else}
    <p class="empty">No switch or router ports documented yet.</p>
  {/each}
</div>
