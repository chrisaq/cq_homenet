<script lang="ts">
  import { api, labelOf, type Entry, type Link, type Viewer } from '../api';
  import type { PatchPanelGroup, PatchPanelRow } from '../topology';

  let {
    panels, all, byId, links, viewer, selectedId, onOpen, onReload, onRun, onNotice,
  }: {
    panels: PatchPanelGroup[];
    all: Entry[];
    byId: Map<string, Entry>;
    links: Link[];
    viewer: Viewer;
    selectedId: string | null;
    onOpen: (id: string) => void;
    onReload: () => Promise<void>;
    onRun: (action: () => Promise<void>) => Promise<void>;
    onNotice: (message: string) => void;
  } = $props();

  let showUnused = $state(false);

  type ConnectSlot = {
    rowKey: string;
    endpointId: string;
    side: 'front' | 'rear';
    title: string;
    replace: boolean;
    excludeIds: Set<string>;
  };

  let activeSlot = $state<ConnectSlot | null>(null);
  let targetQuery = $state('');
  let targetEndpointId = $state('');
  let cableStatus = $state<'documented' | 'planned'>('documented');

  const isAdmin = $derived(viewer.role === 'admin');

  const occupiedEndpoints = $derived.by(() => {
    const set = new Set<string>();
    for (const link of links) {
      if (link.relation !== 'cable' || link.status === 'planned') continue;
      set.add(link.source);
      set.add(link.target);
    }
    return set;
  });

  const allEndpoints = $derived(
    all
      .filter(item => ['port', 'jack'].includes(item.kind) && !item.data.retired)
      .sort((a, b) => labelOf(byId, a.id).localeCompare(labelOf(byId, b.id), undefined, { numeric: true })),
  );

  const filteredTargets = $derived.by(() => {
    if (!activeSlot) return [];
    const q = targetQuery.trim().toLowerCase();
    return allEndpoints.filter(ep => {
      if (activeSlot!.excludeIds.has(ep.id)) return false;
      if (!q) return true;
      return `${labelOf(byId, ep.id)} ${ep.id}`.toLowerCase().includes(q);
    });
  });

  function openSlot(slot: ConnectSlot) {
    if (activeSlot && activeSlot.rowKey === slot.rowKey && activeSlot.side === slot.side && activeSlot.endpointId === slot.endpointId) {
      activeSlot = null;
      return;
    }
    activeSlot = slot;
    targetQuery = '';
    targetEndpointId = '';
    cableStatus = 'documented';
  }

  async function saveConnection(event: SubmitEvent) {
    event.preventDefault();
    if (!activeSlot || !targetEndpointId) return;
    const slot = activeSlot;
    const target = targetEndpointId;
    const status = cableStatus;
    await onRun(async () => {
      await api('/cables/connect', 'POST', {
        endpoint_a: slot.endpointId,
        side_a: slot.side,
        endpoint_b: target,
        status,
        replace: slot.replace,
      });
      activeSlot = null;
      targetEndpointId = '';
      targetQuery = '';
      await onReload();
      onNotice(`Connected ${slot.title}.`);
    });
  }

  async function disconnectCable(cable: Entry | undefined, label: string) {
    if (!cable) return;
    if (!confirm(`Disconnect cable "${cable.name}"?`)) return;
    await onRun(async () => {
      await api('/inventory/' + encodeURIComponent(cable.id), 'DELETE');
      await onReload();
      onNotice(`Disconnected ${label}.`);
    });
  }

  function rowExcludes(row: PatchPanelRow): Set<string> {
    const ids = new Set<string>([row.frontPort.id]);
    if (row.rearPort) ids.add(row.rearPort.id);
    return ids;
  }
</script>

<div class="subview-toolbar">
  <span class="muted">End-to-end horizontal view of patch-panel ports (front ↔ rear), wall jacks, and downstream devices.</span>
  <label><input type="checkbox" bind:checked={showUnused}> Show unlabeled / unused ports</label>
</div>

{#each panels as group (group.panel.id)}
  {@const rows = group.rows.filter(r => showUnused || r.label || r.frontLink || r.jack || r.farDevice || r.rearCable)}
  <section class="card panel-card">
    <header>
      <h3>
        <button type="button" class="text-button" onclick={() => onOpen(group.panel.id)}>{group.panel.name}</button>
        {#if group.locationName}<span class="tag">{group.locationName}</span>{/if}
      </h3>
      <span class="muted">{rows.length} of {group.rows.length} ports shown</span>
    </header>
    <div class="panel-lanes">
      {#each rows as row (row.frontPort.id)}
        {@const slotHere = activeSlot?.rowKey === row.frontPort.id ? activeSlot : null}
        <div class="panel-lane-group">
          <div class="panel-lane" class:is-patched={Boolean(row.frontLink)}>
            <!-- 1. Front side (switch / patch cord) -->
            <div class="lane-cell lane-front">
              {#if row.frontLink}
                <div class="lane-cell-row">
                  <button
                    type="button"
                    class="lane-pill lane-switch"
                    class:is-chosen={selectedId === row.frontLink.port.id}
                    onclick={() => onOpen(row.frontLink!.port.id)}
                  >
                    <strong>{row.frontLink.device.name}</strong>
                    {#if row.frontLink.port.id !== row.frontLink.device.id}
                      <span>· {row.frontLink.port.name}</span>
                    {/if}
                  </button>
                  {#if isAdmin}
                    <button
                      type="button"
                      class="lane-mini-btn"
                      title="Change front-side connection"
                      onclick={() => openSlot({
                        rowKey: row.frontPort.id,
                        endpointId: row.frontPort.id,
                        side: 'front',
                        title: `Panel #${row.portNumber} front`,
                        replace: true,
                        excludeIds: rowExcludes(row),
                      })}
                    >✎</button>
                    <button
                      type="button"
                      class="lane-mini-btn danger"
                      title="Disconnect front cable"
                      onclick={() => disconnectCable(row.frontLink?.cable, `Panel #${row.portNumber} front`)}
                    >×</button>
                  {/if}
                </div>
              {:else if isAdmin}
                <button
                  type="button"
                  class="lane-connect-trigger"
                  onclick={() => openSlot({
                    rowKey: row.frontPort.id,
                    endpointId: row.frontPort.id,
                    side: 'front',
                    title: `Panel #${row.portNumber} front`,
                    replace: false,
                    excludeIds: rowExcludes(row),
                  })}
                >
                  + Connect front
                </button>
              {:else}
                <span class="lane-empty">Unpatched front</span>
              {/if}
            </div>

            <span class="lane-wire" class:wire-active={Boolean(row.frontLink)}></span>

            <!-- 2. Patch panel port (Front ↔ Rear pass-through) -->
            <div class="lane-cell lane-port">
              <button
                type="button"
                class="lane-pill lane-jack"
                class:is-chosen={selectedId === row.frontPort.id || (row.rearPort && selectedId === row.rearPort.id)}
                onclick={() => onOpen(row.frontPort.id)}
              >
                <span class="mono">#{row.portNumber}</span>
                {#if row.label}<span>{row.label}</span>{/if}
              </button>
            </div>

            <span class="lane-wire" class:wire-active={Boolean(row.jack || row.rearCable || row.farDevice)}></span>

            <!-- 3. Rear side (wall jack or direct run) -->
            <div class="lane-cell lane-wall">
              {#if row.jack}
                <div class="lane-cell-row">
                  <button
                    type="button"
                    class="lane-pill lane-room"
                    class:is-chosen={selectedId === row.jack.id}
                    onclick={() => onOpen(row.jack!.id)}
                  >
                    Wall jack · {row.jack.name}
                  </button>
                  {#if isAdmin}
                    <button
                      type="button"
                      class="lane-mini-btn"
                      title="Change rear-side connection"
                      onclick={() => openSlot({
                        rowKey: row.frontPort.id,
                        endpointId: row.frontPort.id,
                        side: 'rear',
                        title: `Panel #${row.portNumber} rear`,
                        replace: true,
                        excludeIds: rowExcludes(row),
                      })}
                    >✎</button>
                    <button
                      type="button"
                      class="lane-mini-btn danger"
                      title="Disconnect rear cable"
                      onclick={() => disconnectCable(row.rearCable, `Panel #${row.portNumber} rear`)}
                    >×</button>
                  {/if}
                </div>
              {:else if row.farDevice && row.rearCable}
                <div class="lane-cell-row">
                  <button
                    type="button"
                    class="lane-pill lane-room"
                    class:is-chosen={selectedId === row.rearCable.id}
                    onclick={() => onOpen(row.rearCable!.id)}
                  >
                    Direct rear run
                  </button>
                  {#if isAdmin}
                    <button
                      type="button"
                      class="lane-mini-btn"
                      title="Change rear-side connection"
                      onclick={() => openSlot({
                        rowKey: row.frontPort.id,
                        endpointId: row.frontPort.id,
                        side: 'rear',
                        title: `Panel #${row.portNumber} rear`,
                        replace: true,
                        excludeIds: rowExcludes(row),
                      })}
                    >✎</button>
                    <button
                      type="button"
                      class="lane-mini-btn danger"
                      title="Disconnect rear cable"
                      onclick={() => disconnectCable(row.rearCable, `Panel #${row.portNumber} rear`)}
                    >×</button>
                  {/if}
                </div>
              {:else if isAdmin}
                <button
                  type="button"
                  class="lane-connect-trigger"
                  onclick={() => openSlot({
                    rowKey: row.frontPort.id,
                    endpointId: row.frontPort.id,
                    side: 'rear',
                    title: `Panel #${row.portNumber} rear`,
                    replace: false,
                    excludeIds: rowExcludes(row),
                  })}
                >
                  + Connect rear
                </button>
              {:else}
                <span class="lane-empty">No wall run</span>
              {/if}
            </div>

            <span class="lane-wire" class:wire-active={Boolean(row.farDevice)}></span>

            <!-- 4. Downstream device (attached to wall jack front or direct rear run) -->
            <div class="lane-cell lane-far">
              {#if row.farDevice}
                <div class="lane-cell-row">
                  <button
                    type="button"
                    class="lane-pill lane-device"
                    class:is-chosen={selectedId === row.farDevice.device.id}
                    onclick={() => onOpen(row.farDevice!.device.id)}
                  >
                    <strong>{row.farDevice.device.name}</strong>
                    {#if row.farDevice.port}<span class="muted"> · {row.farDevice.port.name}</span>{/if}
                  </button>
                  {#if isAdmin && row.jack}
                    <button
                      type="button"
                      class="lane-mini-btn"
                      title="Change device attached to wall jack"
                      onclick={() => openSlot({
                        rowKey: row.frontPort.id,
                        endpointId: row.jack!.id,
                        side: 'front',
                        title: `Wall jack ${row.jack!.name} front`,
                        replace: true,
                        excludeIds: new Set([...rowExcludes(row), row.jack!.id, `${row.jack!.id}/rear`]),
                      })}
                    >✎</button>
                    <button
                      type="button"
                      class="lane-mini-btn danger"
                      title="Disconnect device from wall jack"
                      onclick={() => disconnectCable(row.farDevice?.cable, `Wall jack ${row.jack!.name}`)}
                    >×</button>
                  {/if}
                </div>
              {:else if isAdmin && row.jack}
                <button
                  type="button"
                  class="lane-connect-trigger"
                  onclick={() => openSlot({
                    rowKey: row.frontPort.id,
                    endpointId: row.jack!.id,
                    side: 'front',
                    title: `Wall jack ${row.jack!.name} front`,
                    replace: false,
                    excludeIds: new Set([...rowExcludes(row), row.jack!.id, `${row.jack!.id}/rear`]),
                  })}
                >
                  + Connect device
                </button>
              {:else}
                <span class="lane-empty">—</span>
              {/if}
            </div>
          </div>

          {#if slotHere}
            <form class="lane-connect-bar" onsubmit={saveConnection}>
              <strong class="lane-connect-title">{slotHere.replace ? 'Change' : 'Connect'} {slotHere.title}:</strong>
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
              <button type="button" class="light" onclick={() => { activeSlot = null; }}>Cancel</button>
            </form>
          {/if}
        </div>
      {:else}
        <p class="empty">No patch-panel terminations documented.</p>
      {/each}
    </div>
  </section>
{:else}
  <p class="empty">No patch panels documented.</p>
{/each}
