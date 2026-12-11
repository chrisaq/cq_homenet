<script lang="ts">
  import {
    api, date, labelOf, type Entry, type OuiLookup, type Sighting, type Sort, type Viewer,
  } from '../api';
  import { compareValues, vlanColor, type UnidentifiedHostRow } from '../topology';

  let {
    rows, byId, viewer, opnsenseWriteEnabled = false, onIdentify, onRegisterOpnsense, onOpen,
  }: {
    rows: UnidentifiedHostRow[];
    byId: Map<string, Entry>;
    viewer: Viewer;
    opnsenseWriteEnabled?: boolean;
    onIdentify: (sighting: Sighting) => void;
    onRegisterOpnsense?: (row: UnidentifiedHostRow) => void;
    onOpen: (id: string) => void;
  } = $props();

  type FilterMode = 'active' | 'all' | 'historical' | 'private';

  let mode = $state<FilterMode>('active');
  let query = $state('');
  let sort = $state<Sort>(null);
  let expandedIds = $state<Set<string>>(new Set());

  // On-demand MAC OUI lookup state
  let lookupInput = $state('');
  let lookupResult = $state<OuiLookup | null>(null);
  let lookupError = $state('');
  let lookupBusy = $state(false);

  const activeCount = $derived(rows.filter(r => r.active).length);
  const historicalCount = $derived(rows.length - activeCount);
  const privateCount = $derived(rows.filter(r => r.locallyAdministered).length);

  // If there are no active sightings at all, fall back gracefully when mode is still default
  const effectiveMode = $derived<FilterMode>(mode === 'active' && activeCount === 0 && rows.length > 0 ? 'all' : mode);

  const filtered = $derived.by(() => {
    const q = query.trim().toLowerCase();
    const base = rows.filter(row => {
      if (effectiveMode === 'active' && !row.active) return false;
      if (effectiveMode === 'historical' && row.active) return false;
      if (effectiveMode === 'private' && !row.locallyAdministered) return false;
      if (!q) return true;
      const haystack = [
        row.sighting.mac,
        row.hostname ?? '',
        row.hintNote ?? '',
        row.vendor ?? '',
        row.locallyAdministered ? 'private randomized local mac' : '',
        ...row.ips,
        ...row.vlans.map(v => `vlan ${v.tag} ${v.name ?? ''}`),
        ...row.locations.map(l => l.label),
        ...row.sources.map(s => s.label),
      ].join(' ').toLowerCase();
      return haystack.includes(q);
    });

    if (!sort) {
      return [...base].sort((a, b) =>
        Number(b.active) - Number(a.active)
        || b.lastSeen.localeCompare(a.lastSeen),
      );
    }
    return [...base].sort((a, b) => {
      const av = [
        a.hostname ?? a.hintNote ?? a.sighting.mac,
        a.vendor ?? (a.locallyAdministered ? 'Randomized' : ''),
        a.ips[0] ?? '',
        a.locations[0]?.label ?? '',
        a.lastSeen,
      ][sort!.column];
      const bv = [
        b.hostname ?? b.hintNote ?? b.sighting.mac,
        b.vendor ?? (b.locallyAdministered ? 'Randomized' : ''),
        b.ips[0] ?? '',
        b.locations[0]?.label ?? '',
        b.lastSeen,
      ][sort!.column];
      return compareValues(av, bv) * (sort!.descending ? -1 : 1);
    });
  });

  function toggleSort(column: number) {
    sort = { column, descending: sort?.column === column && !sort.descending };
  }

  function toggleExpanded(id: string) {
    const next = new Set(expandedIds);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    expandedIds = next;
  }

  function relativeTime(iso: string): string {
    const ms = Date.now() - new Date(iso).getTime();
    if (!Number.isFinite(ms)) return date(iso);
    const sec = Math.max(0, Math.floor(ms / 1000));
    if (sec < 60) return 'just now';
    const min = Math.floor(sec / 60);
    if (min < 60) return `${min}m ago`;
    const hr = Math.floor(min / 60);
    if (hr < 24) return `${hr}h ago`;
    const days = Math.floor(hr / 24);
    return `${days}d ago`;
  }

  function methodLabel(method: string): string {
    switch (method) {
      case 'lease': return 'DHCP lease';
      case 'arp': return 'ARP (IPv4)';
      case 'ndp': return 'NDP (IPv6)';
      case 'fdb': return 'Switch MAC table';
      case 'wifi': return 'Wi-Fi association';
      default: return method;
    }
  }

  async function runLookup(event?: SubmitEvent) {
    event?.preventDefault();
    const q = lookupInput.trim();
    if (!q) {
      lookupResult = null;
      lookupError = '';
      return;
    }
    lookupBusy = true;
    lookupError = '';
    try {
      lookupResult = await api<OuiLookup>('/oui/lookup?q=' + encodeURIComponent(q));
    } catch (err) {
      lookupResult = null;
      lookupError = err instanceof Error ? err.message : 'Lookup failed';
    } finally {
      lookupBusy = false;
    }
  }
</script>

<div class="subview-toolbar">
  <div class="pill-group" role="tablist" aria-label="Filter unidentified hosts">
    <button type="button" class="pill" class:active={effectiveMode === 'active'} onclick={() => { mode = 'active'; }}>
      Active now <span class="muted">{activeCount}</span>
    </button>
    <button type="button" class="pill" class:active={effectiveMode === 'all'} onclick={() => { mode = 'all'; }}>
      All <span class="muted">{rows.length}</span>
    </button>
    <button type="button" class="pill" class:active={effectiveMode === 'historical'} onclick={() => { mode = 'historical'; }}>
      Historical <span class="muted">{historicalCount}</span>
    </button>
    <button type="button" class="pill" class:active={effectiveMode === 'private'} onclick={() => { mode = 'private'; }}>
      Private MACs <span class="muted">{privateCount}</span>
    </button>
  </div>
  <div class="filters">
    <input
      type="search"
      aria-label="Search unidentified hosts"
      placeholder="Filter name, vendor, MAC, IP, VLAN, port…"
      bind:value={query}
    />
  </div>
</div>

<section class="card oui-lookup-card">
  <form class="oui-lookup-bar" onsubmit={runLookup}>
    <span class="oui-lookup-title">MAC producer lookup</span>
    <input
      type="search"
      class="mono"
      placeholder="Paste MAC or OUI prefix (e.g. a0:85:e3:27:79:74)…"
      bind:value={lookupInput}
    />
    <button type="submit" class="light" disabled={lookupBusy || lookupInput.trim().length < 6}>
      {lookupBusy ? 'Looking up…' : 'Look up'}
    </button>
    {#if lookupResult || lookupError}
      <button type="button" class="text-button" onclick={() => { lookupInput = ''; lookupResult = null; lookupError = ''; }}>Clear</button>
    {/if}
  </form>
  {#if lookupError}
    <p class="oui-lookup-result error" role="alert">{lookupError}</p>
  {:else if lookupResult}
    <div class="oui-lookup-result">
      <span class="mono">{lookupResult.mac ?? lookupResult.prefix}</span>
      <span>→</span>
      {#if lookupResult.vendor}
        <strong>{lookupResult.vendor}</strong>
      {:else if lookupResult.locally_administered}
        <strong>Randomized / Private MAC</strong>
        <span class="muted">(locally administered — no fixed hardware manufacturer; common on iOS/Android Wi-Fi)</span>
      {:else}
        <span class="muted">No IEEE OUI vendor match for prefix <span class="mono">{lookupResult.prefix}</span></span>
      {/if}
      {#if lookupResult.locally_administered && lookupResult.vendor}
        <span class="tag status-warn">Locally administered</span>
      {/if}
      {#if lookupResult.multicast}
        <span class="tag">Multicast</span>
      {/if}
    </div>
  {/if}
</section>

<section class="card table-card">
  <header>
    <h2>
      Unidentified clients
      <span class="muted">({filtered.length}{filtered.length !== rows.length ? ` of ${rows.length}` : ''})</span>
    </h2>
    <span class="muted small">Transit switch trunks are filtered automatically; expand any row for raw sightings.</span>
  </header>
  <div class="scroll">
    <table class="unknown-table">
      <thead>
        <tr>
          {#each ['Device / MAC', 'Producer', 'IP & VLAN', 'Seen on', 'Last seen'] as col, index}
            <th aria-sort={sort?.column === index ? (sort.descending ? 'descending' : 'ascending') : 'none'}>
              <button class="text-button" type="button" onclick={() => toggleSort(index)}>
                {col}{sort?.column === index ? (sort.descending ? ' ↓' : ' ↑') : ''}
              </button>
            </th>
          {/each}
          <th>Actions</th>
        </tr>
      </thead>
      <tbody>
        {#each filtered as row (row.sighting.id)}
          {@const expanded = expandedIds.has(row.sighting.id)}
          <tr class:unknown-row-historical={!row.active}>
            <td>
              <div class="unknown-identity">
                <div class="unknown-name-line">
                  <span
                    class="node-dot dot-{row.active ? 'up' : 'down'}"
                    title={row.active ? 'Seen in current active window' : 'Historical sighting only'}
                  ></span>
                  {#if row.hostname}
                    <strong>{row.hostname}</strong>
                  {:else if row.hintNote}
                    <span class="unknown-hint">{row.hintNote}</span>
                  {:else}
                    <span class="muted">Unnamed device</span>
                  {/if}
                  {#if !row.active}
                    <span class="tag">Historical</span>
                  {/if}
                </div>
                <div class="unknown-mac-line">
                  <span class="mono muted">{row.sighting.mac}</span>
                  {#if row.locallyAdministered}
                    <span
                      class="tag status-warn"
                      title="Locally administered / randomized MAC address (often iPhone, Android, or Windows Private Wi-Fi Address)"
                    >Private MAC</span>
                  {/if}
                </div>
              </div>
            </td>

            <td>
              {#if row.vendor}
                <span class="unknown-vendor">{row.vendor}</span>
              {:else if row.locallyAdministered}
                <span
                  class="muted"
                  title="Randomized MAC addresses do not belong to a registered hardware vendor"
                >Randomized / Private</span>
              {:else}
                <span class="muted">Unknown vendor</span>
              {/if}
            </td>

            <td>
              <div class="unknown-net-cell">
                {#if row.ips.length}
                  <div class="unknown-ip-list">
                    {#each row.ips.slice(0, 2) as ip (ip)}
                      <span class="mono" class:muted={!row.ipsActive}>{ip}</span>
                    {/each}
                    {#if row.ips.length > 2}
                      <span class="tag" title={row.ips.join(', ')}>+{row.ips.length - 2} more</span>
                    {/if}
                  </div>
                {:else}
                  <span class="muted">Layer 2 only (no IP)</span>
                {/if}
                {#if row.vlans.length}
                  <div class="vlan-chips">
                    {#each row.vlans.slice(0, 3) as vlan (vlan.tag)}
                      <span
                        class="vlan-chip"
                        style="border-color:{vlanColor(vlan.tag)};color:{vlanColor(vlan.tag)}"
                      >
                        VLAN {vlan.tag}{vlan.name ? ` · ${vlan.name}` : ''}
                      </span>
                    {/each}
                    {#if row.vlans.length > 3}
                      <span class="vlan-chip muted" title={row.vlans.map(v => `VLAN ${v.tag}${v.name ? ' ' + v.name : ''}`).join(', ')}>
                        +{row.vlans.length - 3} VLANs
                      </span>
                    {/if}
                  </div>
                {/if}
              </div>
            </td>

            <td>
              <div class="unknown-loc-cell">
                {#if row.locations.length}
                  <div class="unknown-loc-list">
                    {#each row.locations as loc (loc.label)}
                      {#if loc.recordId}
                        <button type="button" class="uplink-chip unknown-loc-btn" onclick={() => onOpen(loc.recordId!)}>
                          {loc.label}
                        </button>
                      {:else}
                        <span class="uplink-chip">{loc.label}</span>
                      {/if}
                    {/each}
                  </div>
                {:else}
                  <span class="muted">—</span>
                {/if}
                <div class="unknown-source-tags">
                  {#each row.sources as src (src.key)}
                    <span
                      class="tag"
                      class:status-ok={src.active}
                      title="{src.title}{src.active ? ' (active)' : ' (historical)'}"
                    >{src.label}</span>
                  {/each}
                </div>
              </div>
            </td>

            <td>
              <span title={date(row.lastSeen)}>{relativeTime(row.lastSeen)}</span>
            </td>

            <td>
              <div class="unknown-actions">
                {#if viewer.role === 'admin'}
                  {#if onRegisterOpnsense}
                    <button
                      type="button"
                      class="primary unknown-id-btn"
                      disabled={!opnsenseWriteEnabled}
                      title={opnsenseWriteEnabled ? 'Create DHCP reservation & DNS override in OPNsense Dnsmasq' : 'Configure OPNsense write credentials (homenet-writer) to enable pushing hosts'}
                      onclick={() => onRegisterOpnsense(row)}
                    >Register in OPNsense</button>
                  {/if}
                  <button type="button" class="light unknown-id-btn" onclick={() => onIdentify(row.sighting)}>Identify locally</button>
                {/if}
                <button
                  type="button"
                  class="text-button small"
                  aria-expanded={expanded}
                  onclick={() => toggleExpanded(row.sighting.id)}
                >
                  {expanded ? 'Hide details' : `Details (${row.sighting.evidence.length})`}
                </button>
              </div>
            </td>
          </tr>

          {#if expanded}
            <tr class="unknown-detail-row">
              <td colspan="6">
                <div class="unknown-detail-box">
                  <div class="unknown-detail-head">
                    <strong>Raw sightings for <span class="mono">{row.sighting.mac}</span></strong>
                    <span class="muted small">{row.sighting.evidence.length} observation{row.sighting.evidence.length === 1 ? '' : 's'}</span>
                  </div>
                  <table class="unknown-evidence-subtable">
                    <thead>
                      <tr>
                        <th>Source</th>
                        <th>Status</th>
                        <th>IP</th>
                        <th>Reported name</th>
                        <th>Port / AP</th>
                        <th>VLAN</th>
                        <th>Last seen</th>
                      </tr>
                    </thead>
                    <tbody>
                      {#each row.sighting.evidence as ev, i (`${ev.dataset}:${ev.method}:${ev.ip ?? ''}:${ev.attachment ?? ''}:${ev.vlan ?? ''}:${i}`)}
                        <tr>
                          <td>
                            <span>{methodLabel(ev.method)}</span>
                            <span class="muted small"> · {ev.dataset}</span>
                          </td>
                          <td>
                            <span class="tag status-{ev.active ? 'ok' : 'neutral'}">{ev.active ? 'Active' : 'Historical'}</span>
                          </td>
                          <td class="mono">{ev.ip ?? '—'}</td>
                          <td>{ev.name && ev.name !== '*' ? ev.name : '—'}</td>
                          <td>
                            {#if ev.attachment}
                              <button type="button" class="text-button" onclick={() => onOpen(ev.attachment!)}>
                                {labelOf(byId, ev.attachment)}
                              </button>
                            {:else}
                              <span class="muted">—</span>
                            {/if}
                          </td>
                          <td>{ev.vlan != null ? `VLAN ${ev.vlan}` : '—'}</td>
                          <td class="muted">{date(ev.last_seen)}</td>
                        </tr>
                      {/each}
                    </tbody>
                  </table>
                </div>
              </td>
            </tr>
          {/if}
        {:else}
          <tr>
            <td colspan="6" class="empty">
              {#if rows.length === 0}
                No unidentified clients have been observed.
              {:else}
                No unidentified clients match the current filter.
              {/if}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>
