<script lang="ts">
  import {
    api, date, display, EDITABLE_KINDS, labelOf, PHYSICAL_KINDS, title,
    type Entry, type Link, type Sighting, type Sort, type Viewer,
  } from '../api';
  import { compareValues } from '../topology';

  let {
    current, all, byId, links, sightings, viewer, canGoBack,
    onBack, onOpen, onEdit, onDeleted, onReload, onShowOnMap, onShowOnFloorPlan, onRun, onNotice,
  }: {
    current: Entry;
    all: Entry[];
    byId: Map<string, Entry>;
    links: Link[];
    sightings: Sighting[];
    viewer: Viewer;
    canGoBack: boolean;
    onBack: () => void;
    onOpen: (id: string) => void;
    onEdit: (entry: Entry) => void;
    onDeleted: () => Promise<void>;
    onReload: () => Promise<void>;
    onShowOnMap: (mode: 'physical' | 'logical', id: string) => void;
    onShowOnFloorPlan?: (id: string) => void;
    onRun: (action: () => Promise<void>) => Promise<void>;
    onNotice: (message: string) => void;
  } = $props();

  let portSort: Sort = $state(null);

  $effect(() => {
    void current.id;
    portSort = null;
  });

  function nextSort(column: number) {
    portSort = { column, descending: portSort?.column === column && !portSort.descending };
  }

  function sorted<T>(rows: T[], sort: Sort, values: (row: T) => unknown[]): T[] {
    if (!sort) return rows;
    return [...rows].sort((a, b) => compareValues(values(a)[sort.column], values(b)[sort.column]) * (sort.descending ? -1 : 1));
  }

  const label = (id: string) => labelOf(byId, id);
  const isPhysical = $derived((PHYSICAL_KINDS as readonly string[]).includes(current.kind));
  const isEditable = $derived((EDITABLE_KINDS as readonly string[]).includes(current.kind));
  const identifiedMacs = $derived(Array.isArray(current.data.identified_macs)
    ? current.data.identified_macs.filter((m): m is string => typeof m === 'string') : []);

  const trace = $derived.by(() => {
    if (!['jack', 'port', 'cable'].includes(current.kind)) return [];
    const visited = new Set<string>();
    const pending = current.kind === 'cable' ? Object.values(current.refs) : [current.id];
    const path: Link[] = [];
    for (const next of pending) {
      if (visited.has(next)) continue;
      visited.add(next);
      for (const link of links) {
        if (!['cable', 'pass_through'].includes(link.relation) || link.status === 'planned'
          || (link.source !== next && link.target !== next) || path.some(edge => edge.id === link.id)) continue;
        path.push(link);
        pending.push(link.source === next ? link.target : link.source);
      }
    }
    return path;
  });

  const connected = $derived(trace.flatMap(wire => [wire.source, wire.target])
    .filter((id, index, path) => id !== current.id && path.indexOf(id) === index
      && trace.filter(wire => wire.source === id || wire.target === id).length === 1));

  const planned = $derived(links.filter(wire => wire.relation === 'cable' && wire.status === 'planned'
    && [wire.source, wire.target].includes(current.id)));

  const attached = $derived(sightings.flatMap(item => item.evidence
    .filter(row => item.host_id === current.id || row.attachment === current.id)
    .map(row => ({ ...row, host: byId.get(item.host_id ?? ''), mac: item.mac, key: `${item.id}:${row.dataset}:${row.method}:${row.attachment ?? ''}:${row.ip ?? ''}` }))));

  const children = $derived(current.kind === 'device' || current.kind === 'panel'
    ? all.filter(row => row.refs.device === current.id || row.refs.panel === current.id) : []);
</script>

<section class="detail-body">
  {#if canGoBack}
    <div class="drawer-nav">
      <button class="text-button" type="button" onclick={onBack}>← Back</button>
    </div>
  {/if}
  <p class="drawer-tags">
    <span class="tag">{current.dataset}</span>
    {#if current.data.retired}<span class="tag status-warn">Retired</span>{/if}
  </p>

  {#if current.kind === 'host'}
    <div class="inline-actions">
      <button class="text-button" type="button" onclick={() => onShowOnMap('physical', current.id)}>Show on physical map</button>
      <button class="text-button" type="button" onclick={() => onShowOnMap('logical', current.id)}>Show on logical map</button>
    </div>
  {/if}

  {#if isPhysical}
    <h3>Floor plan placement</h3>
    {#if current.placement}
      <div class="fp-drawer-card">
        <div class="mono fp-drawer-path">{current.placement.location_path}</div>
        <div class="fp-drawer-meta muted">
          ({current.placement.x_m.toFixed(2)} m, {current.placement.y_m.toFixed(2)} m{current.placement.z_m !== null && current.placement.z_m !== undefined ? `, z=${current.placement.z_m.toFixed(1)} m` : ''})
          {#if current.placement.mount} · {current.placement.mount}{/if}
        </div>
        {#if onShowOnFloorPlan}
          <button class="text-button" type="button" onclick={() => onShowOnFloorPlan(current.id)}>Show on floor plan →</button>
        {/if}
      </div>
    {:else}
      <p class="muted">Not placed on floor plan yet.
        {#if onShowOnFloorPlan}
          <button class="text-button" type="button" onclick={() => onShowOnFloorPlan(current.id)}>Open floor plan</button>
        {/if}
      </p>
    {/if}

    <h3>Legacy location</h3>
    {#if viewer.role === 'admin'}
      {#key current.id}
        <form class="location-editor" onsubmit={event => {
          event.preventDefault();
          const value = new FormData(event.currentTarget).get('location');
          void onRun(async () => {
            await api('/physical-location', 'PUT', { record_id: current.id, location_id: value || null });
            await onReload();
            onNotice('Location saved.');
          });
        }}>
          <label>Assigned location
            <select name="location" value={current.location_id ?? ''}>
              <option value="">Unassigned</option>
              {#each all.filter(row => row.kind === 'location') as location (location.id)}
                <option value={location.id}>{location.name}</option>
              {/each}
            </select>
          </label>
          <button class="light" type="submit">Save location</button>
        </form>
      {/key}
    {:else}
      <p>{byId.get(current.location_id ?? '')?.name || 'Unassigned'}</p>
    {/if}
  {/if}

  {#if identifiedMacs.length}
    <h3>Explicitly linked MACs</h3>
    <ul class="mac-list">
      {#each identifiedMacs as mac (mac)}
        <li>
          <span class="mono">{mac}</span>
          {#if viewer.role === 'admin'}
            <button class="text-button danger-link" type="button" onclick={() => onRun(async () => {
              await api('/inventory/' + current.id + '/identified-mac/' + encodeURIComponent(mac), 'DELETE');
              await onReload();
              onNotice(`Unlinked ${mac}.`);
            })}>Unlink</button>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}

  <dl>
    <dt>Record ID</dt><dd class="mono">{current.id}</dd>
    {#each Object.entries(current.data).filter(([k]) => k !== 'identified_macs') as [key, value] (key)}
      <dt>{title(key)}</dt><dd>{display(value)}</dd>
    {/each}
    {#each Object.entries(current.refs).filter(([key]) => key !== 'location' || !isPhysical) as [key, id] (key)}
      <dt>{title(key)}</dt>
      <dd><button class="text-button" type="button" onclick={() => onOpen(id)}>{byId.get(id)?.name || id}{byId.get(id)?.data.retired ? ' (retired)' : ''}</button></dd>
    {/each}
  </dl>

  {#if current.kind === 'device' || current.kind === 'panel'}
    <h3>{current.kind === 'panel' ? 'Panel terminations' : 'Ports and interfaces'}</h3>
    {#if children.length}
      <div class="scroll">
        <table>
          <thead>
            <tr>
              {#each ['Name', 'Type', 'Status'] as col, index}
                <th aria-sort={portSort?.column === index ? (portSort.descending ? 'descending' : 'ascending') : 'none'}>
                  <button class="text-button" type="button" onclick={() => nextSort(index)}>
                    {col}{portSort?.column === index ? (portSort.descending ? ' ↓' : ' ↑') : ''}
                  </button>
                </th>
              {/each}
            </tr>
          </thead>
          <tbody>
            {#each sorted(children, portSort ?? { column: 0, descending: false }, child => [child.data.port_number ?? child.name, child.kind, child.data.status]) as child (child.id)}
              <tr>
                <td><button class="text-button" type="button" onclick={() => onOpen(child.id)}>{child.name}</button></td>
                <td>{display(child.data.side || child.data.medium || child.kind)}</td>
                <td>{child.data.status == null ? 'Unknown' : display(child.data.status)}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    {:else}
      <p class="muted">No ports documented.</p>
    {/if}
  {/if}

  {#if ['port', 'jack'].includes(current.kind)}
    <h3>Connected to</h3>
    {#if connected.length}
      <ul>{#each connected as id (id)}<li><button class="text-button" type="button" onclick={() => onOpen(id)}>{label(id)}</button></li>{/each}</ul>
    {:else}
      <p class="muted">No far endpoint documented.</p>
    {/if}
  {/if}

  {#if trace.length}
    <h3>Cable path</h3>
    <ul>
      {#each trace as wire (wire.id)}
        <li>
          <button class="text-button" type="button" onclick={() => onOpen(wire.source)}>{label(wire.source)}</button>
          <span> ↔ </span>
          <button class="text-button" type="button" onclick={() => onOpen(wire.target)}>{label(wire.target)}</button>
        </li>
      {/each}
    </ul>
  {/if}

  {#if planned.length}
    <h3>Planned connections</h3>
    <ul>
      {#each planned as wire (wire.id)}
        {@const id = wire.source === current.id ? wire.target : wire.source}
        <li><button class="text-button" type="button" onclick={() => onOpen(id)}>{label(id)}</button></li>
      {/each}
    </ul>
  {/if}

  {#if attached.length}
    <h3>Observed attachments</h3>
    <ul>
      {#each attached as row (row.key)}
        <li>
          {#if row.host}<button class="text-button" type="button" onclick={() => row.host && onOpen(row.host.id)}>{row.host.name}</button>{:else}{row.name || row.mac}{/if}
          · {row.method} · {row.dataset} · {date(row.last_seen)}{#if !row.active} · Historical{/if}
          {#if row.attachment} · <button class="text-button" type="button" onclick={() => row.attachment && onOpen(row.attachment)}>{label(row.attachment)}</button>{/if}
        </li>
      {/each}
    </ul>
  {/if}

  {#if current.alternatives.length}
    <details><summary>Other records for this ID</summary><pre>{JSON.stringify(current.alternatives, null, 2)}</pre></details>
  {/if}

  {#if viewer.role === 'admin' && isEditable}
    <div class="form-actions">
      <button class="primary" type="button" onclick={() => onEdit(current)}>Edit local inventory</button>
      {#if current.dataset === 'local'}
        <button class="light" type="button" onclick={() => onRun(async () => {
          if (!confirm('Delete this local record?')) return;
          await api('/inventory/' + current.id, 'DELETE');
          await onDeleted();
        })}>Delete local record</button>
      {/if}
    </div>
  {/if}
</section>
