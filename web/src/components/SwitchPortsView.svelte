<script lang="ts">
  import { vlanColor, type SwitchPortGroup, type SwitchPortItem } from '../topology';

  let {
    groups, selectedId, onOpen,
  }: {
    groups: SwitchPortGroup[];
    selectedId: string | null;
    onOpen: (id: string) => void;
  } = $props();

  let selectedSwitch = $state('');
  let activeOnly = $state(true);
  let filter = $state('');

  const visibleGroups = $derived(groups.filter(g => !selectedSwitch || g.device.id === selectedSwitch));

  function portVisible(port: SwitchPortItem): boolean {
    if (activeOnly && port.status === 'down' && !port.uplinkTarget && !port.hosts.length) return false;
    if (!filter.trim()) return true;
    const q = filter.trim().toLowerCase();
    return port.displayName.toLowerCase().includes(q)
      || (port.uplinkTarget?.device.name.toLowerCase().includes(q) ?? false)
      || (port.uplinkTarget?.viaPanel?.toLowerCase().includes(q) ?? false)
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
            class:is-uplink={Boolean(port.uplinkTarget)}
            class:is-chosen={selectedId === port.port.id}
            title="{port.displayName}: {port.status}{port.speedLabel ? ' · ' + port.speedLabel : ''}{port.uplinkTarget ? ' → ' + port.uplinkTarget.device.name : ''}"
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
            <tr><th>Port</th><th>Link</th><th>VLANs</th><th>Connected device / hosts</th></tr>
          </thead>
          <tbody>
            {#each shownPorts as port (port.port.id)}
              <tr class:row-highlight={selectedId === port.port.id || port.hosts.some(h => h.host.id === selectedId)}>
                <td><button type="button" class="text-button mono" onclick={() => onOpen(port.port.id)}>{port.displayName}</button></td>
                <td>
                  <span class="tag status-{port.status === 'up' ? 'ok' : port.status === 'down' ? 'error' : 'neutral'}">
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
                    {/if}
                    {#each port.hosts as item (item.host.id)}
                      <button type="button" class="host-chip" class:is-chosen={selectedId === item.host.id} onclick={() => onOpen(item.host.id)}>
                        <span class="node-dot dot-{item.active ? 'up' : 'down'}"></span>
                        <span>{item.host.name}</span>
                        {#if item.ip}<span class="mono muted">{item.ip}</span>{/if}
                      </button>
                    {/each}
                    {#if !port.uplinkTarget && !port.hosts.length}
                      <span class="muted">No observed device</span>
                    {/if}
                  </div>
                </td>
              </tr>
            {:else}
              <tr><td colspan="4" class="empty">No ports match the current filter.</td></tr>
            {/each}
          </tbody>
        </table>
      </div>
    </section>
  {:else}
    <p class="empty">No switch or router ports documented yet.</p>
  {/each}
</div>
