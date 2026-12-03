<script lang="ts">
  import { display, recordSearchText, statusTone, title, type Entry, type Sort } from '../api';
  import { compareValues } from '../topology';

  let {
    sectionId, kinds, all, byId, onOpen,
  }: {
    sectionId: string;
    kinds: string[];
    all: Entry[];
    byId: Map<string, Entry>;
    onOpen: (id: string) => void;
  } = $props();

  let filter = $state('');
  let kind = $state('');
  let showRetired = $state(false);
  let sort: Sort = $state(null);

  $effect(() => {
    void sectionId;
    filter = '';
    kind = '';
    sort = null;
  });

  function nextSort(column: number) {
    sort = { column, descending: sort?.column === column && !sort.descending };
  }

  function locationName(row: Entry): string {
    return row.placement?.location_path || byId.get(row.location_id ?? '')?.name || '';
  }

  function addressSummary(row: Entry): unknown {
    return row.data.cidr || row.data.ip || row.data.ips || row.data.reference_ip || row.data.addresses || row.data.start;
  }

  function macSummary(row: Entry): unknown {
    return row.data.mac || row.data.macs || row.data.identified_macs;
  }

  function detailSummary(row: Entry): unknown {
    return row.data.cidr || row.data.ip || row.data.ips || row.data.reference_ip || row.data.action || row.data.role || row.data.label || row.data.status;
  }

  const columns = $derived.by(() => {
    if (sectionId === 'firewall') return ['Name', 'Type', 'Action', 'Interface', 'Direction', 'Source → Dest', 'Source'];
    if (sectionId === 'inventory') return ['Name', 'Type', 'Address', 'MAC', 'Location', 'Source'];
    if (sectionId === 'logical') return ['Name', 'Type', 'Tag / CIDR', 'Gateway / Details', 'Source'];
    return ['Name', 'Type', 'Details', 'Location', 'Source'];
  });

  function rowValues(row: Entry): unknown[] {
    if (sectionId === 'firewall') {
      return [
        row.name, row.kind, row.data.action ?? row.data.type, row.data.interface,
        row.data.direction, `${display(row.data.source_net)} → ${display(row.data.destination_net)}`, row.dataset,
      ];
    }
    if (sectionId === 'inventory') {
      return [row.name, row.kind, addressSummary(row), macSummary(row), locationName(row), row.dataset];
    }
    if (sectionId === 'logical') {
      return [row.name, row.kind, row.data.tag ?? row.data.cidr ?? row.data.addresses, row.data.gateway ?? row.data.documented_gateway ?? row.data.nat_status ?? row.data.status, row.dataset];
    }
    return [row.name, row.kind, detailSummary(row), locationName(row), row.dataset];
  }

  const matching = $derived.by(() => {
    const needle = filter.trim().toLowerCase();
    const base = all
      .filter(item => (showRetired || !item.data.retired) && kinds.includes(item.kind) && (!kind || kind === item.kind)
        && (!needle || recordSearchText(item, byId).includes(needle)))
      .sort((a, b) => sectionId === 'firewall' && a.kind === 'rule' && b.kind === 'rule'
        ? display(a.data.interface).localeCompare(display(b.data.interface))
          || Number(a.data.position ?? 0) - Number(b.data.position ?? 0)
        : 0);
    if (!sort) return base;
    return [...base].sort((a, b) => compareValues(rowValues(a)[sort!.column], rowValues(b)[sort!.column]) * (sort!.descending ? -1 : 1));
  });
</script>

<section class="card table-card">
  <header>
    <h2>{sectionId === 'firewall' ? 'Rules and aliases' : 'Inventory'} <span class="muted">({matching.length})</span></h2>
    <div class="filters">
      <input aria-label="Search inventory" placeholder="Search inventory…" bind:value={filter}>
      <label><input type="checkbox" bind:checked={showRetired}> Show retired</label>
      <select aria-label="Record type" bind:value={kind}>
        <option value="">All types</option>
        {#each kinds as value}<option value={value}>{title(value)}</option>{/each}
      </select>
    </div>
  </header>
  <div class="scroll">
    <table>
      <thead>
        <tr>
          {#each columns as col, index}
            <th aria-sort={sort?.column === index ? (sort.descending ? 'descending' : 'ascending') : 'none'}>
              <button class="text-button" type="button" onclick={() => nextSort(index)}>
                {col}{sort?.column === index ? (sort.descending ? ' ↓' : ' ↑') : ''}
              </button>
            </th>
          {/each}
        </tr>
      </thead>
      <tbody>
        {#each matching as row (row.id)}
          <tr>
            <td>
              <button class="text-button" type="button" onclick={() => onOpen(row.id)}>{row.name}</button>
              {#if row.data.retired}<span class="tag status-warn">Retired</span>{/if}
            </td>
            <td><span class="tag">{title(row.kind)}</span></td>
            {#if sectionId === 'firewall'}
              <td>{#if row.data.action}<span class="tag status-{statusTone(String(row.data.action) === 'pass' ? 'ok' : 'error')}">{display(row.data.action)}</span>{:else}{display(row.data.type)}{/if}</td>
              <td>{display(row.data.interface)}</td>
              <td>{display(row.data.direction)}</td>
              <td class="table-detail">{row.kind === 'rule' ? `${display(row.data.source_net)} → ${display(row.data.destination_net)}` : display(row.data.content)}</td>
            {:else if sectionId === 'inventory'}
              <td class="mono">{display(addressSummary(row))}</td>
              <td class="mono">{display(macSummary(row))}</td>
              <td>{locationName(row) || '—'}</td>
            {:else if sectionId === 'logical'}
              <td class="mono">{display(row.data.tag ?? row.data.cidr ?? row.data.addresses)}</td>
              <td class="table-detail">{display(row.data.gateway ?? row.data.documented_gateway ?? row.data.nat_status ?? row.data.status)}</td>
            {:else}
              <td class="table-detail">{display(detailSummary(row))}{#if row.data.interface} · {display(row.data.interface)}{/if}</td>
              <td>{locationName(row) || '—'}</td>
            {/if}
            <td class="muted">{row.dataset}</td>
          </tr>
        {:else}
          <tr><td colspan={columns.length} class="empty">No records match this view.</td></tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>
