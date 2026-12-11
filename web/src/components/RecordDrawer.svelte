<script lang="ts">
  import {
    api, date, display, EDITABLE_KINDS, labelOf, PHYSICAL_KINDS, title,
    type Entry, type Link, type PushCapabilities, type PushSwitchCapability, type Sighting, type Sort, type Viewer,
  } from '../api';
  import { buildCableAdjacency, compareValues, effectivePortLink, formatSpeed, tracePortToFarDevice } from '../topology';

  let {
    current, all, byId, links, sightings, viewer, canGoBack, pushCaps = null,
    onBack, onOpen, onEdit, onEditOpnsenseHost, onEditPortVlanRecord, onDeleted, onReload, onShowOnMap, onShowOnFloorPlan, onRun, onNotice,
  }: {
    current: Entry;
    all: Entry[];
    byId: Map<string, Entry>;
    links: Link[];
    sightings: Sighting[];
    viewer: Viewer;
    canGoBack: boolean;
    pushCaps?: PushCapabilities | null;
    onBack: () => void;
    onOpen: (id: string) => void;
    onEdit: (entry: Entry) => void;
    onEditOpnsenseHost?: (entry: Entry, action: 'update' | 'delete') => void;
    onEditPortVlanRecord?: (port: Entry, cap: PushSwitchCapability) => void;
    onDeleted: () => Promise<void>;
    onReload: () => Promise<void>;
    onShowOnMap: (mode: 'physical' | 'logical', id: string) => void;
    onShowOnFloorPlan?: (id: string) => void;
    onRun: (action: () => Promise<void>) => Promise<void>;
    onNotice: (message: string) => void;
  } = $props();

  let portSort: Sort = $state(null);
  let connectSide = $state<'front' | 'rear' | 'single' | null>(null);
  let connectTarget = $state('');
  let connectQuery = $state('');
  let connectReplace = $state(false);

  $effect(() => {
    void current.id;
    portSort = null;
    connectSide = null;
    connectTarget = '';
    connectQuery = '';
    connectReplace = false;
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
  const hasCollectorLayer = $derived(
    !['local', 'wiki'].includes(current.dataset)
      || current.alternatives.some(alt => !['local', 'wiki'].includes((alt as Entry).dataset ?? '')),
  );
  const hasLocalLayer = $derived(
    current.dataset === 'local'
      || current.alternatives.some(alt => (alt as Entry).dataset === 'local'),
  );
  const canDeleteRecord = $derived(
    isEditable && ((!hasCollectorLayer && ['local', 'wiki'].includes(current.dataset)) || hasLocalLayer),
  );
  const identifiedMacs = $derived(Array.isArray(current.data.identified_macs)
    ? current.data.identified_macs.filter((m): m is string => typeof m === 'string') : []);
  const isOpnsenseHostRecord = $derived(
    current.dataset === 'opnsense:hosts' && (current.kind === 'reservation' || current.kind === 'dns'),
  );
  const currentPortPushCap = $derived.by(() => {
    if (current.kind !== 'port' || !current.refs.device || !pushCaps) return null;
    return pushCaps.switches.find(c => c.record_id === current.refs.device) ?? null;
  });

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

  const cableAdj = $derived.by(() => buildCableAdjacency(links, true));

  function childPortSummary(child: Entry): { statusText: string; peerId: string | null; peerLabel: string } {
    if (child.kind !== 'port') {
      return {
        statusText: child.data.status == null ? 'Unknown' : display(child.data.status),
        peerId: null,
        peerLabel: '—',
      };
    }
    const traced = child.refs.device ? tracePortToFarDevice(child.id, byId, cableAdj) : null;
    const directLink = links.find(w => w.relation === 'cable' && w.status !== 'planned' && (w.source === child.id || w.target === child.id));
    const directOtherId = directLink ? (directLink.source === child.id ? directLink.target : directLink.source) : null;
    const peerId = traced?.farPort.id ?? directOtherId;
    const peerLabel = peerId ? label(peerId) : '—';
    const linkInfo = effectivePortLink(child, traced?.farPort, traced?.planned ?? false);
    let statusText: string;
    if (child.data.status != null && String(child.data.status).trim() !== '') {
      const spd = formatSpeed(linkInfo.speedMbps);
      statusText = spd && linkInfo.status === 'up' ? `${display(child.data.status)} · ${spd}` : display(child.data.status);
    } else if (linkInfo.inferred) {
      const spd = formatSpeed(linkInfo.speedMbps);
      statusText = linkInfo.status === 'up'
        ? (spd ? `Up · ${spd} (peer)` : 'Up (peer)')
        : `${title(linkInfo.status)} (peer)`;
    } else {
      statusText = 'Unknown';
    }
    return { statusText, peerId, peerLabel };
  }

  // Dual-side pass-through awareness for patch panel ports and wall jacks
  const isPassThroughEndpoint = $derived(
    (current.kind === 'port' && Boolean(current.refs.panel)) || current.kind === 'jack',
  );

  const sidePair = $derived.by(() => {
    if (!isPassThroughEndpoint) return null;
    let front: Entry = current;
    let rear: Entry | null = null;
    if (current.refs.pass_through && byId.has(current.refs.pass_through)) {
      front = byId.get(current.refs.pass_through)!;
      rear = current;
    } else {
      rear = all.find(r => r.kind === current.kind && r.refs.pass_through === current.id && !r.data.retired) ?? null;
    }

    const activeCableFor = (epId: string | null) => {
      if (!epId) return null;
      const ln = links.find(w => w.relation === 'cable' && w.status !== 'planned' && (w.source === epId || w.target === epId));
      if (!ln) return null;
      const otherId = ln.source === epId ? ln.target : ln.source;
      return { link: ln, cable: byId.get(ln.record_id) ?? null, otherId };
    };

    const frontCable = activeCableFor(front.id);
    const rearCable = activeCableFor(rear?.id ?? null);
    // For a legacy single-sided wall jack (no rear record yet) whose cable comes from a panel rear port,
    // show that existing run under Rear so the user can clearly connect a device to the Front side.
    if (current.kind === 'jack' && !rear && frontCable) {
      const other = byId.get(frontCable.otherId);
      if (other?.refs.panel || other?.data.side === 'rear') {
        return { front, rear: null, frontCable: null, rearCable: frontCable };
      }
    }
    return { front, rear, frontCable, rearCable };
  });

  const singlePortCable = $derived.by(() => {
    if (current.kind !== 'port' || current.refs.panel) return null;
    const ln = links.find(w => w.relation === 'cable' && w.status !== 'planned' && (w.source === current.id || w.target === current.id));
    if (!ln) return null;
    const otherId = ln.source === current.id ? ln.target : ln.source;
    return { link: ln, cable: byId.get(ln.record_id) ?? null, otherId };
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

  const connectChoices = $derived.by(() => {
    const exclude = new Set<string>([current.id]);
    if (sidePair) {
      exclude.add(sidePair.front.id);
      if (sidePair.rear) exclude.add(sidePair.rear.id);
    }
    const q = connectQuery.trim().toLowerCase();
    return all
      .filter(item => ['port', 'jack'].includes(item.kind) && !item.data.retired && !exclude.has(item.id))
      .sort((a, b) => labelOf(byId, a.id).localeCompare(labelOf(byId, b.id), undefined, { numeric: true }))
      .filter(ep => !q || `${labelOf(byId, ep.id)} ${ep.id}`.toLowerCase().includes(q));
  });

  function startConnect(side: 'front' | 'rear' | 'single', replace: boolean) {
    if (connectSide === side && connectReplace === replace) {
      connectSide = null;
      return;
    }
    connectSide = side;
    connectReplace = replace;
    const existingTarget = !replace
      ? ''
      : side === 'single'
        ? (singlePortCable?.otherId ?? '')
        : side === 'front'
          ? (sidePair?.frontCable?.otherId ?? '')
          : (sidePair?.rearCable?.otherId ?? '');
    connectTarget = existingTarget;
    connectQuery = '';
  }

  async function submitConnect(event: SubmitEvent) {
    event.preventDefault();
    if (!connectSide || !connectTarget) return;
    const side = connectSide;
    const target = connectTarget;
    const replace = connectReplace;
    const endpointA = sidePair ? sidePair.front.id : current.id;
    await onRun(async () => {
      await api('/cables/connect', 'POST', {
        endpoint_a: endpointA,
        side_a: side === 'single' ? null : side,
        endpoint_b: target,
        replace,
      });
      connectSide = null;
      connectTarget = '';
      connectQuery = '';
      await onReload();
      onNotice(side === 'single' ? 'Cable connected.' : `Connected ${side} side.`);
    });
  }

  async function disconnectCableId(cableId: string | undefined) {
    if (!cableId) return;
    if (!confirm('Disconnect this cable?')) return;
    await onRun(async () => {
      await api('/inventory/' + encodeURIComponent(cableId), 'DELETE');
      await onReload();
      onNotice('Cable disconnected.');
    });
  }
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
              {#each ['Name', 'Type', 'Status', 'Connected to'] as col, index}
                <th aria-sort={portSort?.column === index ? (portSort.descending ? 'descending' : 'ascending') : 'none'}>
                  <button class="text-button" type="button" onclick={() => nextSort(index)}>
                    {col}{portSort?.column === index ? (portSort.descending ? ' ↓' : ' ↑') : ''}
                  </button>
                </th>
              {/each}
            </tr>
          </thead>
          <tbody>
            {#each sorted(children, portSort ?? { column: 0, descending: false }, child => {
              const summary = childPortSummary(child);
              return [child.data.port_number ?? child.name, child.kind, summary.statusText, summary.peerLabel];
            }) as child (child.id)}
              {@const summary = childPortSummary(child)}
              <tr>
                <td><button class="text-button" type="button" onclick={() => onOpen(child.id)}>{child.name}</button></td>
                <td>{display(child.data.side || child.data.medium || child.kind)}</td>
                <td>{summary.statusText}</td>
                <td>
                  {#if summary.peerId}
                    <button class="text-button" type="button" onclick={() => onOpen(summary.peerId!)}>{summary.peerLabel}</button>
                  {:else}
                    <span class="muted">—</span>
                  {/if}
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    {:else}
      <p class="muted">No ports documented.</p>
    {/if}
  {/if}

  {#if sidePair}
    <h3>{current.kind === 'jack' ? 'Wall jack sides (Rear ↔ Front)' : 'Patch panel sides (Front ↔ Rear)'}</h3>
    <div class="dual-side-card">
      <div class="side-row">
        <div class="side-meta">
          <span class="tag">Front side</span>
          {#if sidePair.frontCable}
            <button class="text-button" type="button" onclick={() => onOpen(sidePair!.frontCable!.otherId)}>
              {label(sidePair.frontCable.otherId)}
            </button>
          {:else}
            <span class="muted">Not connected</span>
          {/if}
        </div>
        {#if viewer.role === 'admin'}
          <div class="side-actions">
            {#if sidePair.frontCable}
              <button class="text-button" type="button" onclick={() => startConnect('front', true)}>Change</button>
              <button class="text-button danger-link" type="button" onclick={() => disconnectCableId(sidePair?.frontCable?.cable?.id)}>Disconnect</button>
            {:else}
              <button class="text-button" type="button" onclick={() => startConnect('front', false)}>+ Connect front</button>
            {/if}
          </div>
        {/if}
      </div>

      <div class="side-row">
        <div class="side-meta">
          <span class="tag">Rear side</span>
          {#if sidePair.rearCable}
            <button class="text-button" type="button" onclick={() => onOpen(sidePair!.rearCable!.otherId)}>
              {label(sidePair.rearCable.otherId)}
            </button>
          {:else}
            <span class="muted">Not connected</span>
          {/if}
        </div>
        {#if viewer.role === 'admin'}
          <div class="side-actions">
            {#if sidePair.rearCable}
              <button class="text-button" type="button" onclick={() => startConnect('rear', true)}>Change</button>
              <button class="text-button danger-link" type="button" onclick={() => disconnectCableId(sidePair?.rearCable?.cable?.id)}>Disconnect</button>
            {:else}
              <button class="text-button" type="button" onclick={() => startConnect('rear', false)}>+ Connect rear</button>
            {/if}
          </div>
        {/if}
      </div>

      {#if viewer.role === 'admin' && (connectSide === 'front' || connectSide === 'rear')}
        <form class="side-connect-form" onsubmit={submitConnect}>
          <div class="small muted">
            {connectReplace ? 'Replace' : 'Attach'} <strong>{connectSide} side</strong> cable to:
          </div>
          <input type="search" placeholder="Filter ports or jacks…" bind:value={connectQuery} />
          <select bind:value={connectTarget} required>
            <option value="">Choose a port or jack ({connectChoices.length})…</option>
            {#each connectChoices as ep (ep.id)}
              <option value={ep.id}>{labelOf(byId, ep.id)}{occupiedEndpoints.has(ep.id) ? ' (cabled)' : ''}</option>
            {/each}
          </select>
          <div class="form-actions">
            <button class="primary" type="submit" disabled={!connectTarget}>Connect</button>
            <button class="light" type="button" onclick={() => { connectSide = null; }}>Cancel</button>
          </div>
        </form>
      {/if}
    </div>
  {:else if current.kind === 'port'}
    <h3>Direct cable</h3>
    <div class="dual-side-card">
      <div class="side-row">
        <div class="side-meta">
          {#if singlePortCable}
            <button class="text-button" type="button" onclick={() => onOpen(singlePortCable!.otherId)}>
              {label(singlePortCable.otherId)}
            </button>
          {:else}
            <span class="muted">Not cabled</span>
          {/if}
        </div>
        {#if viewer.role === 'admin'}
          <div class="side-actions">
            {#if singlePortCable}
              <button class="text-button" type="button" onclick={() => startConnect('single', true)}>Change</button>
              <button class="text-button danger-link" type="button" onclick={() => disconnectCableId(singlePortCable?.cable?.id)}>Disconnect</button>
            {:else}
              <button class="text-button" type="button" onclick={() => startConnect('single', false)}>+ Connect cable</button>
            {/if}
          </div>
        {/if}
      </div>
      {#if viewer.role === 'admin' && connectSide === 'single'}
        <form class="side-connect-form" onsubmit={submitConnect}>
          <input type="search" placeholder="Filter ports or jacks…" bind:value={connectQuery} />
          <select bind:value={connectTarget} required>
            <option value="">Choose a port or jack ({connectChoices.length})…</option>
            {#each connectChoices as ep (ep.id)}
              <option value={ep.id}>{labelOf(byId, ep.id)}{occupiedEndpoints.has(ep.id) ? ' (cabled)' : ''}</option>
            {/each}
          </select>
          <div class="form-actions">
            <button class="primary" type="submit" disabled={!connectTarget}>Connect</button>
            <button class="light" type="button" onclick={() => { connectSide = null; }}>Cancel</button>
          </div>
        </form>
      {/if}
    </div>
  {/if}

  {#if ['port', 'jack'].includes(current.kind)}
    <h3>Connected to (end-to-end)</h3>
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

  {#if viewer.role === 'admin' && isOpnsenseHostRecord && pushCaps?.opnsense_dnsmasq && onEditOpnsenseHost}
    <div class="form-actions">
      <button class="primary" type="button" onclick={() => onEditOpnsenseHost(current, 'update')}>Edit in OPNsense</button>
      <button class="light" type="button" onclick={() => onEditOpnsenseHost(current, 'delete')}>Delete from OPNsense</button>
    </div>
  {/if}

  {#if viewer.role === 'admin' && currentPortPushCap && onEditPortVlanRecord}
    <div class="form-actions">
      <button class="primary" type="button" onclick={() => onEditPortVlanRecord(current, currentPortPushCap!)}>Push VLANs to switch</button>
    </div>
  {/if}

  {#if viewer.role === 'admin' && isEditable}
    <div class="form-actions">
      <button class="primary" type="button" onclick={() => onEdit(current)}>Edit local inventory</button>
      {#if canDeleteRecord}
        <button class="light" type="button" onclick={() => onRun(async () => {
          const promptText = hasCollectorLayer
            ? 'Remove local edits and revert to collected data?'
            : `Delete "${current.name}" from inventory?`;
          if (!confirm(promptText)) return;
          await api('/inventory/' + current.id, 'DELETE');
          await onDeleted();
        })}>{hasCollectorLayer ? 'Remove local edits' : 'Delete record'}</button>
      {/if}
    </div>
  {/if}
</section>
