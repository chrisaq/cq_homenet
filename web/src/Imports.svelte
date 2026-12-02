<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { api, ApiError, date, statusTone, type Entry } from './api';

  type Proposal = {
    id: string; source: string; kind: string; status: string; actor: string;
    created_at: string; resolved_at?: string | null; undo_of: string | null;
    has_journal?: boolean; can_undo: boolean;
  };
  type Run = { id: number; source: string; status: string; captured_at: string; detail: string | null; coverage: string | null };
  type Change = { table: string; key: string[]; before: Record<string, unknown> | null; after: Record<string, unknown> | null };
  type Preview = {
    proposals: Array<{ id: string; source: string; kind: string; captured_at: string | null; coverage: string | null }>;
    revision: string;
    changes: Change[];
    conflicts: string[];
    replaceable_conflicts?: string[];
    missing_references: string[][];
    removal_warnings?: Record<string, string[][]>;
  };
  type ExportBundle = { records: Array<{ id: string; dataset: string; name: string }> };
  type DiffEntry = { path: string; kind: 'added' | 'removed' | 'changed'; before: unknown; after: unknown };

  let { records, onpublished }: { records: Entry[]; onpublished: () => Promise<void> } = $props();
  let proposals: Proposal[] = $state([]);
  let runs: Run[] = $state([]);
  let picked: string[] = $state([]);
  let exportPicked: string[] = $state([]);
  let preview = $state<Preview | null>(null);
  let bundle: ExportBundle | null = $state(null);
  let removals: string[] = $state([]);
  let replacements: string[] = $state([]);
  let search = $state('');
  let error = $state('');
  let notice = $state('');
  let busy = $state(false);
  let reviewSection: HTMLElement | undefined = $state();
  let openChanges: string[] = $state([]);
  let rawJsonChanges: string[] = $state([]);
  const batchLimit = 30;
  const exportLimit = 1000;

  const captureIds = $derived(proposals.filter(item => item.kind === 'capture' && item.status === 'pending').map(item => item.id));
  const selectedCaptureCount = $derived(picked.filter(id => captureIds.includes(id)).length);
  const allSelected = $derived(selectedCaptureCount === Math.min(captureIds.length, batchLimit));
  const reviewingBundle = $derived.by(() => preview?.proposals.some(proposal => proposal.kind === 'bundle') ?? false);
  const reviewingUndo = $derived.by(() => preview?.proposals.some(proposal => proposal.kind === 'undo') ?? false);

  const changeId = (change: Change) => JSON.stringify([change.table, change.key]);
  const allRemovalIds = $derived.by(() => preview ? preview.changes.filter(c => !c.after).map(changeId) : []);
  const allReplacementIds = $derived.by(() => preview && reviewingBundle
    ? preview.changes.filter(c => c.before && c.after).map(changeId) : []);
  const allRemovalsChecked = $derived(allRemovalIds.length > 0 && allRemovalIds.every(id => removals.includes(id)));
  const allReplacementsChecked = $derived(allReplacementIds.length > 0 && allReplacementIds.every(id => replacements.includes(id)));

  const choices = $derived(records.filter(item => !search || (item.id + ' ' + item.name).toLowerCase().includes(search.toLowerCase())));

  async function reload() {
    const result = await api<{ proposals: Proposal[]; runs: Run[] }>('/imports');
    proposals = result.proposals;
    runs = result.runs;
    const stillPending = picked.filter(id => result.proposals.some(item => item.id === id && item.status === 'pending'));
    if (stillPending.length !== picked.length) select(stillPending);
  }

  async function run(action: () => Promise<void>) {
    if (busy) return;
    busy = true;
    error = '';
    notice = '';
    try { await action(); }
    catch (exception) { error = exception instanceof Error ? exception.message : 'Request failed'; }
    finally { busy = false; }
  }

  function select(ids: string[]) {
    picked = ids;
    preview = null;
    removals = [];
    replacements = [];
    openChanges = [];
    rawJsonChanges = [];
  }

  function selectCapture(id: string, checked: boolean) {
    const current = picked.filter(item => captureIds.includes(item));
    select(checked ? [...current, id] : current.filter(item => item !== id));
  }

  async function getPreview() {
    const ids = [...picked];
    select(ids);
    const next = await api<Preview>('/imports/preview', 'POST', { ids });
    preview = next;
    // Undo proposals require all reversal removals to be selected.
    if (next.proposals.some(proposal => proposal.kind === 'undo')) {
      removals = next.changes.filter(change => !change.after).map(changeId);
    }
    await tick();
    reviewSection?.focus({ preventScroll: true });
    reviewSection?.scrollIntoView({ block: 'start' });
  }

  async function approve() {
    if (!preview) return;
    try {
      await api('/imports/approve', 'POST', { ids: picked, revision: preview.revision, removals, replacements });
    } catch (exception) {
      if (exception instanceof ApiError && exception.status === 409) {
        const next = await api<Preview>('/imports/preview', 'POST', { ids: picked }).catch(() => null);
        if (next && next.revision !== preview.revision) {
          select(picked);
          preview = next;
        }
      }
      throw exception;
    }
    select([]);
    await onpublished();
    await reload();
    notice = 'Import approved.';
  }

  async function upload(file: File) {
    const result = await api<{ id: string | null }>('/imports', 'POST', JSON.parse(await file.text()));
    await reload();
    const pending = proposals.find(item => item.id === result.id && item.status === 'pending');
    if (pending) {
      select([pending.id]);
      await getPreview();
    }
    notice = pending ? 'File staged for review.' : 'No new proposal was created (already matches active or dismissed state).';
  }

  function download() {
    if (!bundle) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(bundle, null, 2) + '\n'], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'homenet-inventory.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function parseRow(value: Record<string, unknown> | null): Record<string, unknown> | null {
    if (!value) return null;
    if (typeof value.payload === 'string') {
      try {
        return JSON.parse(value.payload) as Record<string, unknown>;
      } catch {
        return value;
      }
    }
    return value;
  }

  function rowBody(value: Record<string, unknown> | null): string {
    const parsed = parseRow(value);
    return parsed ? JSON.stringify(parsed, null, 2) : '—';
  }

  function flatten(obj: Record<string, unknown> | null, prefix = ''): Map<string, unknown> {
    const result = new Map<string, unknown>();
    if (!obj) return result;
    for (const [k, v] of Object.entries(obj)) {
      const path = prefix ? `${prefix}.${k}` : k;
      if (v && typeof v === 'object' && !Array.isArray(v)) {
        for (const [subKey, subVal] of flatten(v as Record<string, unknown>, path)) {
          result.set(subKey, subVal);
        }
      } else {
        result.set(path, v);
      }
    }
    return result;
  }

  function fieldDiffs(change: Change): DiffEntry[] {
    const beforeMap = flatten(parseRow(change.before));
    const afterMap = flatten(parseRow(change.after));
    const keys = [...new Set([...beforeMap.keys(), ...afterMap.keys()])].sort();
    const out: DiffEntry[] = [];
    for (const path of keys) {
      const hasBefore = beforeMap.has(path);
      const hasAfter = afterMap.has(path);
      const bVal = beforeMap.get(path);
      const aVal = afterMap.get(path);
      if (!hasBefore && hasAfter) out.push({ path, kind: 'added', before: undefined, after: aVal });
      else if (hasBefore && !hasAfter) out.push({ path, kind: 'removed', before: bVal, after: undefined });
      else if (JSON.stringify(bVal) !== JSON.stringify(aVal)) out.push({ path, kind: 'changed', before: bVal, after: aVal });
    }
    return out;
  }

  function formatDiffValue(value: unknown): string {
    return value === undefined ? '—' : typeof value === 'string' ? value : JSON.stringify(value);
  }

  onMount(() => { void run(reload); });
</script>

{#if error}<p class="error" role="alert">{error}</p>{/if}
{#if notice}<p class="notice" role="status">{notice}</p>{/if}

<section class="card table-card import-card">
  <header>
    <h2>Import inbox</h2>
    <div class="filters">
      <label class="light file-control">Upload JSON for review
        <input type="file" accept=".json,application/json" aria-describedby="import-upload-help" disabled={busy} onchange={event => {
          const file = event.currentTarget.files?.[0];
          event.currentTarget.value = '';
          if (file) void run(() => upload(file));
        }}>
      </label>
      <button class="light" type="button" disabled={busy} onclick={() => run(reload)}>Refresh</button>
      <button class="primary" type="button" disabled={busy || picked.length === 0} onclick={() => run(getPreview)}>
        Preview selected{picked.length ? ` (${picked.length})` : ''}
      </button>
    </div>
  </header>
  <p class="import-help" id="import-upload-help">Upload a Homenet export or a device capture to review its changes before importing.</p>
  <div class="scroll">
    <table>
      <thead>
        <tr>
          <th>
            {#if captureIds.length}
              <button class="text-button" type="button" disabled={busy} onclick={() => select(allSelected ? [] : captureIds.slice(0, batchLimit))}>
                {allSelected ? 'Clear selection' : captureIds.length > batchLimit ? `Select first ${batchLimit} captures` : 'Select all captures'}
              </button>
            {:else}Review{/if}
          </th>
          <th>Source</th><th>Status</th><th>Staged</th><th>Action</th>
        </tr>
      </thead>
      <tbody>
        {#each proposals as item (item.id)}
          <tr>
            <td>
              {#if item.status === 'pending' && item.kind === 'capture'}
                <input aria-label={'Review ' + item.source} type="checkbox" checked={picked.includes(item.id)}
                  disabled={busy || (selectedCaptureCount === batchLimit && !picked.includes(item.id))}
                  onchange={event => selectCapture(item.id, event.currentTarget.checked)}>
              {:else if item.status === 'pending'}
                <button class="text-button" type="button" disabled={busy} onclick={() => run(async () => {
                  select([item.id]);
                  await getPreview();
                })}>Preview</button>
              {/if}
            </td>
            <td>{item.source} · <span class="muted">{item.kind}</span></td>
            <td><span class="tag status-{statusTone(item.status)}">{item.status}</span></td>
            <td>{date(item.created_at)}</td>
            <td>
              {#if item.status === 'pending'}
                <button class="text-button" type="button" disabled={busy} onclick={() => run(async () => {
                  await api('/imports/' + item.id + '/dismiss', 'POST'); select(picked.filter(id => id !== item.id)); await reload();
                })}>Dismiss</button>
              {:else if item.can_undo}
                <button class="text-button" type="button" disabled={busy} onclick={() => run(async () => {
                  const result = await api<{ id: string }>('/imports/' + item.id + '/undo', 'POST');
                  await reload(); select([result.id]); await getPreview();
                })}>Stage undo</button>
              {:else if item.status === 'applied' && !item.has_journal}
                <span class="muted">Applied in batch</span>
              {/if}
            </td>
          </tr>
        {:else}
          <tr><td colspan="5" class="empty">No imports have been staged.</td></tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>

{#if preview}
  <section class="card table-card import-card" bind:this={reviewSection} tabindex="-1" aria-labelledby="import-preview-title">
    <header>
      <h2 id="import-preview-title">Review proposed changes <span class="muted">({preview.changes.length})</span></h2>
      <div class="filters">
        {#if allRemovalIds.length > 0 && !reviewingUndo}
          <button class="light" type="button" disabled={busy} onclick={() => { removals = allRemovalsChecked ? [] : [...allRemovalIds]; }}>
            {allRemovalsChecked ? 'Deselect removals' : `Select all removals (${allRemovalIds.length})`}
          </button>
        {/if}
        {#if allReplacementIds.length > 0}
          <button class="light" type="button" disabled={busy} onclick={() => { replacements = allReplacementsChecked ? [] : [...allReplacementIds]; }}>
            {allReplacementsChecked ? 'Deselect replacements' : `Select all replacements (${allReplacementIds.length})`}
          </button>
        {/if}
        <button class="primary" type="button" disabled={busy || preview.conflicts.length > 0} onclick={() => run(approve)}>Approve selected changes</button>
      </div>
    </header>
    {#each preview.proposals as proposal (proposal.id)}
      {#if proposal.captured_at || proposal.coverage}
        <p class="import-meta">{proposal.source} · {date(proposal.captured_at)} · {proposal.coverage || 'Coverage unspecified'}</p>
      {/if}
    {/each}
    {#each preview.conflicts as conflict}<p class="error import-banner" role="alert">{conflict}</p>{/each}
    {#each preview.replaceable_conflicts ?? [] as conflict}<p class="import-message">{conflict}</p>{/each}
    {#each preview.missing_references as [item, target]}<p class="error import-banner" role="alert">{item} requires {target}</p>{/each}
    <div class="scroll">
      <table>
        <thead><tr><th>Change</th><th>Record</th><th>Diff</th><th>Include</th></tr></thead>
        <tbody>
          {#each preview.changes as change (changeId(change))}
            {@const id = changeId(change)}
            {@const warnings = preview.removal_warnings?.[id] ?? []}
            <tr>
              <td>
                <span class="tag status-{!change.before ? 'ok' : !change.after ? 'error' : 'warn'}">
                  {!change.before ? 'Add' : !change.after ? 'Remove' : 'Update'}
                </span>
              </td>
              <td>
                <span class="mono">{change.table} · {change.key.join(' / ')}</span>
                {#if warnings.length}
                  <div class="removal-warning">Removing breaks: {warnings.map(([a, b]) => `${a} → ${b}`).join(', ')}</div>
                {/if}
              </td>
              <td>
                <details ontoggle={event => {
                  if (event.currentTarget.open) {
                    if (!openChanges.includes(id)) openChanges = [...openChanges, id];
                  } else {
                    openChanges = openChanges.filter(item => item !== id);
                  }
                }}>
                  <summary>Changes</summary>
                  {#if openChanges.includes(id)}
                    {@const diffs = fieldDiffs(change)}
                    <div class="diff-controls">
                      <button class="text-button" type="button" onclick={() => {
                        rawJsonChanges = rawJsonChanges.includes(id)
                          ? rawJsonChanges.filter(x => x !== id) : [...rawJsonChanges, id];
                      }}>{rawJsonChanges.includes(id) ? 'Show field diff' : 'Show raw JSON'}</button>
                    </div>
                    {#if rawJsonChanges.includes(id)}
                      <div class="import-diff"><pre>{rowBody(change.before)}</pre><pre>{rowBody(change.after)}</pre></div>
                    {:else}
                      <table class="field-diff">
                        <tbody>
                          {#each diffs as entry (entry.path)}
                            <tr class="diff-{entry.kind}">
                              <td class="mono">{entry.path}</td>
                              <td class="mono">{formatDiffValue(entry.before)}</td>
                              <td class="mono">{formatDiffValue(entry.after)}</td>
                            </tr>
                          {/each}
                        </tbody>
                      </table>
                    {/if}
                  {/if}
                </details>
              </td>
              <td>
                {#if !change.after}
                  <input type="checkbox" aria-label="Include removal" value={id} bind:group={removals}>
                {:else if change.before && reviewingBundle}
                  <input type="checkbox" aria-label="Replace existing value" value={id} bind:group={replacements}>
                {:else}
                  Included
                {/if}
              </td>
            </tr>
          {:else}
            <tr><td colspan="4" class="empty">No published inventory changes.</td></tr>
          {/each}
        </tbody>
      </table>
    </div>
  </section>
{/if}

<section class="card table-card import-card">
  <header>
    <h2>Portable inventory export</h2>
    <div class="filters">
      {#if exportPicked.length}
        <button class="light" type="button" disabled={busy} onclick={() => { exportPicked = []; bundle = null; }}>
          Clear ({exportPicked.length})
        </button>
      {/if}
      <button class="light" type="button" disabled={busy || !exportPicked.length || exportPicked.length > exportLimit} onclick={() => run(async () => { bundle = await api<ExportBundle>('/inventory/export', 'POST', { ids: exportPicked }); })}>
        Preview selection
      </button>
      <button class="primary" type="button" disabled={busy} onclick={() => run(async () => { bundle = await api<ExportBundle>('/inventory/export', 'POST', {}); })}>
        Preview full export
      </button>
    </div>
  </header>
  <div class="import-picker">
    <input aria-label="Find components to export" placeholder="Find components…" bind:value={search}>
    {#if exportPicked.length > exportLimit}
      <p class="error" role="alert">Select at most {exportLimit} records (currently {exportPicked.length}).</p>
    {/if}
    <div class="export-choices scroll">
      {#each choices as item (item.id)}
        <label>
          <input type="checkbox" value={item.id} bind:group={exportPicked} onchange={() => { bundle = null; }}>
          {item.name} <span class="muted">{item.id}</span>
        </label>
      {/each}
    </div>
  </div>
  {#if bundle}
    <header>
      <h2>{bundle.records.length} inventory layers</h2>
      <button class="primary" type="button" onclick={download}>Download JSON bundle</button>
    </header>
    <ul class="export-choices scroll">
      {#each bundle.records as item (item.dataset + '/' + item.id)}
        <li>{item.name} · <span class="mono">{item.id}</span> · <span class="muted">{item.dataset}</span></li>
      {/each}
    </ul>
  {/if}
</section>

<section class="card table-card import-card">
  <header><h2>Recent collection runs</h2></header>
  <div class="scroll">
    <table>
      <thead><tr><th>Source</th><th>Result</th><th>Captured</th><th>Coverage</th></tr></thead>
      <tbody>
        {#each runs as item (item.id)}
          <tr>
            <td class="mono">{item.source}</td>
            <td><span class="tag status-{statusTone(item.status)}">{item.status}</span></td>
            <td>{date(item.captured_at)}</td>
            <td>{item.detail || item.coverage || '—'}</td>
          </tr>
        {:else}
          <tr><td colspan="4" class="empty">No collection runs yet.</td></tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>
