<script lang="ts">
  import type { Entry } from '../api';
  import { vlanColor, type LogicalSegment } from '../topology';

  let {
    segments, unassignedHosts, selectedId, onOpen,
  }: {
    segments: LogicalSegment[];
    unassignedHosts: Entry[];
    selectedId: string | null;
    onOpen: (id: string) => void;
  } = $props();

  let filter = $state('');
  let activeOnly = $state(false);

  function matchesHost(host: LogicalSegment['hosts'][number]): boolean {
    if (activeOnly && !host.active) return false;
    if (!filter.trim()) return true;
    const q = filter.trim().toLowerCase();
    return host.host.name.toLowerCase().includes(q)
      || (host.ip?.toLowerCase().includes(q) ?? false)
      || (host.mac?.toLowerCase().includes(q) ?? false)
      || (host.physicalLabel?.toLowerCase().includes(q) ?? false);
  }
</script>

<div class="subview-toolbar">
  <span class="muted">Hosts grouped strictly inside their own VLAN / subnet with physical switch or AP attachment.</span>
  <div class="filters">
    <input aria-label="Filter hosts by name, IP, MAC, or switch" placeholder="Filter host, IP, MAC, switch…" bind:value={filter}>
    <label><input type="checkbox" bind:checked={activeOnly}> Active sightings only</label>
  </div>
</div>

<div class="vlan-board">
  {#each segments as seg (seg.id)}
    {@const shown = seg.hosts.filter(matchesHost)}
    {#if !filter.trim() || shown.length > 0}
      <section class="card vlan-column" style="border-top: 4px solid {vlanColor(seg.vlanTag)}">
        <header>
          <div>
            <h3>
              <button type="button" class="text-button" onclick={() => onOpen(seg.recordId)}>{seg.title}</button>
            </h3>
            <div class="mono muted vlan-cidr">{seg.subtitle}</div>
          </div>
          <span class="tag">{shown.length}</span>
        </header>
        <ul class="vlan-host-list">
          {#each shown as item (item.host.id)}
            <li class:is-chosen={selectedId === item.host.id}>
              <div class="vlan-host-main">
                <span class="node-dot dot-{item.active ? 'up' : 'down'}" title={item.active ? 'Active sighting' : 'Idle / static'}></span>
                <button type="button" class="text-button" onclick={() => onOpen(item.host.id)}>{item.host.name}</button>
                {#if item.ip}<span class="mono muted">{item.ip}</span>{/if}
              </div>
              {#if item.physicalLabel}
                <button type="button" class="attach-pill" onclick={() => item.physicalTargetId && onOpen(item.physicalTargetId)}>
                  {item.physicalLabel}
                </button>
              {/if}
            </li>
          {:else}
            <li class="muted empty-row">No matching hosts in this segment.</li>
          {/each}
        </ul>
      </section>
    {/if}
  {/each}

  {#if unassignedHosts.length > 0 && !activeOnly}
    {@const shownUnassigned = unassignedHosts.filter(h => !filter.trim() || h.name.toLowerCase().includes(filter.trim().toLowerCase()))}
    {#if shownUnassigned.length > 0}
      <section class="card vlan-column" style="border-top: 4px solid #95a7ad">
        <header>
          <div>
            <h3>Unassigned hosts</h3>
            <div class="muted vlan-cidr">No matching subnet or VLAN</div>
          </div>
          <span class="tag">{shownUnassigned.length}</span>
        </header>
        <ul class="vlan-host-list">
          {#each shownUnassigned as host (host.id)}
            <li class:is-chosen={selectedId === host.id}>
              <div class="vlan-host-main">
                <span class="node-dot dot-down"></span>
                <button type="button" class="text-button" onclick={() => onOpen(host.id)}>{host.name}</button>
              </div>
            </li>
          {/each}
        </ul>
      </section>
    {/if}
  {/if}
</div>
