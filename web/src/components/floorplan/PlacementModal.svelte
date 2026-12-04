<script lang="ts">
  import type { Entry } from '../../api';
  import type { DevicePlacement, MountKind, PlacedItem, SitePlan } from '../../siteplan/schema.ts';
  import { deriveHeightBand, HEIGHT_BANDS, parseDottedLocation, slugifySegment } from '../../siteplan/schema.ts';
  import { distanceM, resolveOverlappingZones, roundM } from '../../siteplan/geometry.ts';

  const MOUNTS: MountKind[] = ['floor', 'shelf', 'rack', 'wall', 'ceiling', 'desk', 'outdoor'];

  let {
    plan,
    entries,
    placedItems,
    levelId,
    xM,
    yM,
    initialRecordId = null,
    existingPlacement = null,
    onSave,
    onDelete,
    onClose,
  }: {
    plan: SitePlan;
    entries: Entry[];
    placedItems: PlacedItem[];
    levelId: string;
    xM: number;
    yM: number;
    initialRecordId?: string | null;
    existingPlacement?: DevicePlacement | null;
    onSave: (recordId: string, body: {
      level_id: string;
      x_m: number;
      y_m: number;
      z_m: number | null;
      mount: MountKind | null;
      attrs: Record<string, string>;
      location_segments: string[];
    }) => Promise<void>;
    onDelete?: (recordId: string) => Promise<void>;
    onClose: () => void;
  } = $props();

  const placeableEntries = $derived(
    entries
      .filter(e => !e.data.retired && ['device', 'host', 'panel', 'jack'].includes(e.kind))
      .sort((a, b) => a.name.localeCompare(b.name)),
  );

  let recordId = $state('');
  let coordX = $state(0);
  let coordY = $state(0);
  let zInput = $state('');
  let mount = $state<MountKind | ''>('');
  let heightBand = $state('');
  let extraAttrs = $state<Array<{ key: string; value: string }>>([]);
  let locationPath = $state('');
  let selectedZoneId = $state<string | null>(null);
  let leafSegment = $state('');
  let saving = $state(false);
  let submitError = $state('');

  const level = $derived(plan.levels.find(l => l.id === levelId) ?? null);
  const overlapping = $derived(resolveOverlappingZones(plan, levelId, coordX, coordY));

  // Initialize form state from props once on mount / prop change
  $effect(() => {
    recordId = existingPlacement?.record_id ?? initialRecordId ?? '';
    coordX = roundM(existingPlacement?.x_m ?? xM, 0.01);
    coordY = roundM(existingPlacement?.y_m ?? yM, 0.01);
    zInput = existingPlacement?.z_m !== null && existingPlacement?.z_m !== undefined ? String(existingPlacement.z_m) : '';
    mount = existingPlacement?.mount ?? '';
    const existingAttrs = existingPlacement?.attrs ?? {};
    heightBand = existingAttrs.height ?? '';
    extraAttrs = Object.entries(existingAttrs)
      .filter(([k]) => k !== 'height')
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([key, value]) => ({ key, value }));
    const zonesAtSpot = resolveOverlappingZones(plan, levelId, coordX, coordY);
    if (existingPlacement) {
      locationPath = existingPlacement.location_path;
      const match = zonesAtSpot.find(z => existingPlacement.location_path === z.dotted || existingPlacement.location_path.startsWith(z.dotted + '.'));
      selectedZoneId = match?.zoneId ?? null;
    } else if (zonesAtSpot.length > 0) {
      locationPath = zonesAtSpot[0].dotted;
      selectedZoneId = zonesAtSpot[0].zoneId;
    } else {
      locationPath = level?.path_prefix.join('.') ?? '';
      selectedZoneId = null;
    }
    leafSegment = '';
    submitError = '';
  });

  const parsedPath = $derived(parseDottedLocation(locationPath));

  const colocated = $derived(
    placedItems
      .filter(item =>
        item.level_id === levelId
        && item.id !== recordId
        && distanceM([item.x_m, item.y_m], [coordX, coordY]) <= 0.45,
      )
      .sort((a, b) => (b.z_m ?? -1) - (a.z_m ?? -1)),
  );

  function pickZone(zoneId: string, dotted: string) {
    selectedZoneId = zoneId;
    locationPath = dotted;
  }

  function appendLeaf() {
    const clean = slugifySegment(leafSegment);
    if (!clean) return;
    const base = locationPath.trim().replace(/\.+$/, '');
    locationPath = base ? `${base}.${clean}` : clean;
    leafSegment = '';
  }

  async function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    submitError = '';
    if (!recordId) {
      submitError = 'Choose a device or host to place.';
      return;
    }
    if (parsedPath.error) {
      submitError = parsedPath.error;
      return;
    }
    const zVal = zInput.trim() === '' ? null : Number(zInput);
    if (zVal !== null && (!Number.isFinite(zVal) || zVal < -10 || zVal > 50)) {
      submitError = 'Elevation z_m must be a number between -10 and 50 meters.';
      return;
    }
    saving = true;
    try {
      const attrs: Record<string, string> = {};
      if (heightBand.trim()) attrs.height = heightBand.trim();
      for (const row of extraAttrs) {
        const k = row.key.trim();
        const v = row.value.trim();
        if (k && v) attrs[k] = v;
      }
      await onSave(recordId, {
        level_id: levelId,
        x_m: roundM(coordX, 0.01),
        y_m: roundM(coordY, 0.01),
        z_m: zVal !== null ? roundM(zVal, 0.01) : null,
        mount: mount ? mount : null,
        attrs,
        location_segments: parsedPath.segments,
      });
    } catch (err) {
      submitError = err instanceof Error ? err.message : 'Failed to save placement';
    } finally {
      saving = false;
    }
  }

  async function handleRemove() {
    if (!existingPlacement || !onDelete) return;
    saving = true;
    submitError = '';
    try {
      await onDelete(existingPlacement.record_id);
    } catch (err) {
      submitError = err instanceof Error ? err.message : 'Failed to remove placement';
    } finally {
      saving = false;
    }
  }
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
<div class="fp-modal-backdrop" role="dialog" aria-modal="true" aria-label="Place device on floor plan" tabindex="-1" onclick={e => { if (e.target === e.currentTarget) onClose(); }} onkeydown={e => { if (e.key === 'Escape') onClose(); }}>
  <div class="fp-modal">
    <header class="fp-modal-head">
      <div>
        <span class="muted">{existingPlacement ? 'Edit placement' : 'Place device'} · {level?.name ?? levelId}</span>
        <h3>{existingPlacement ? (entries.find(e => e.id === recordId)?.name ?? recordId) : 'Assign position & location path'}</h3>
      </div>
      <button type="button" class="close" aria-label="Close placement dialog" onclick={onClose}>×</button>
    </header>

    <form class="fp-modal-body" onsubmit={handleSubmit}>
      {#if !existingPlacement && !initialRecordId}
        <label>
          Device / Host
          <select bind:value={recordId} required>
            <option value="">Choose a device or host…</option>
            {#each placeableEntries as item (item.id)}
              <option value={item.id}>
                {item.name} ({item.kind}{item.data.role ? ` · ${item.data.role}` : ''})
                {item.placement ? ` — currently at ${item.placement.location_path}` : ''}
              </option>
            {/each}
          </select>
        </label>
      {:else}
        <div class="fp-selected-device">
          <span class="tag">{entries.find(e => e.id === recordId)?.kind ?? 'device'}</span>
          <strong>{entries.find(e => e.id === recordId)?.name ?? recordId}</strong>
          <span class="mono muted">{recordId}</span>
        </div>
      {/if}

      <div class="fp-field-section">
        <div class="fp-field-label">
          <span>Detected zones at ({coordX.toFixed(2)} m, {coordY.toFixed(2)} m)</span>
          {#if overlapping.length > 1}
            <span class="tag status-warn">{overlapping.length} overlapping zones</span>
          {/if}
        </div>
        {#if overlapping.length > 0}
          <div class="fp-zone-chips">
            {#each overlapping as cand (cand.zoneId)}
              <button
                type="button"
                class="fp-zone-chip"
                class:active={selectedZoneId === cand.zoneId}
                onclick={() => pickZone(cand.zoneId, cand.dotted)}
              >
                <span class="fp-zone-chip-name">{cand.name}</span>
                <span class="mono fp-zone-chip-path">{cand.dotted}</span>
              </button>
            {/each}
          </div>
        {:else}
          <p class="muted fp-hint">No drawn zone contains this point — using level prefix <span class="mono">{level?.path_prefix.join('.') || '—'}</span>.</p>
        {/if}
      </div>

      <label>
        Final location path (dot-separated, cross-project format)
        <input
          type="text"
          class="mono"
          bind:value={locationPath}
          placeholder="House_ground.bedroom.table.shelf_2"
          required
        />
        {#if parsedPath.error}
          <span class="fp-validation-err">{parsedPath.error}</span>
        {:else}
          <span class="fp-validation-ok">
            Valid path · {parsedPath.segments.length} {parsedPath.segments.length === 1 ? 'segment' : 'segments'}:
            <span class="mono">{parsedPath.segments.join(' › ')}</span>
          </span>
        {/if}
      </label>

      <div class="fp-leaf-row">
        <input
          type="text"
          bind:value={leafSegment}
          placeholder="Add leaf not in drawing (e.g. shelf_2, rack_u4, top_drawer)"
          onkeydown={e => { if (e.key === 'Enter') { e.preventDefault(); appendLeaf(); } }}
        />
        <button type="button" class="light" onclick={appendLeaf} disabled={!leafSegment.trim()}>+ Append leaf</button>
      </div>

      <div class="fp-grid-3">
        <label>
          X (m)
          <input type="number" step="0.05" bind:value={coordX} required />
        </label>
        <label>
          Y (m)
          <input type="number" step="0.05" bind:value={coordY} required />
        </label>
        <label>
          Height z (m)
          <input type="number" step="0.1" bind:value={zInput} placeholder="e.g. 1.2" />
        </label>
      </div>

      <label>
        Mount type
        <select bind:value={mount}>
          <option value="">Unspecified</option>
          {#each MOUNTS as m}
            <option value={m}>{m}</option>
          {/each}
        </select>
      </label>

      <div class="fp-field-section">
        <div class="fp-field-label">
          <span>Vertical height (optional — omitted if blank)</span>
          {#if zInput.trim() !== ''}
            <button type="button" class="light fp-btn-xs" onclick={() => {
              const band = deriveHeightBand(Number(zInput), level?.ceiling_height_m);
              if (band) heightBand = band;
            }}>Auto from z</button>
          {/if}
        </div>
        <div class="pill-group">
          <button type="button" class="pill" class:active={heightBand === ''} onclick={() => { heightBand = ''; }}>None</button>
          {#each HEIGHT_BANDS as band (band)}
            <button type="button" class="pill" class:active={heightBand === band} onclick={() => { heightBand = band; }}>
              {band[0].toUpperCase() + band.slice(1)}
            </button>
          {/each}
        </div>
      </div>

      <div class="fp-field-section">
        <div class="fp-field-label">
          <span>Placement attributes (optional)</span>
          <button type="button" class="light fp-btn-xs" onclick={() => { extraAttrs = [...extraAttrs, { key: '', value: '' }]; }}>+ Add attribute</button>
        </div>
        {#each extraAttrs as row, idx (idx)}
          <div class="fp-leaf-row">
            <input type="text" placeholder="key (e.g. rack_u)" bind:value={row.key} />
            <input type="text" placeholder="value (e.g. 4)" bind:value={row.value} />
            <button type="button" class="light fp-btn-xs" aria-label="Remove attribute" onclick={() => { extraAttrs = extraAttrs.filter((_, i) => i !== idx); }}>×</button>
          </div>
        {/each}
      </div>

      {#if colocated.length > 0}
        <div class="fp-colocated-box">
          <div class="fp-field-label">
            <span>Co-located items within 0.45 m ({colocated.length})</span>
            <span class="muted">Stacking supported</span>
          </div>
          <ul>
            {#each colocated as other (other.id)}
              <li>
                <strong>{other.label}</strong>
                <span class="mono muted">{other.location_path}</span>
                {#if other.z_m !== null && other.z_m !== undefined}
                  <span class="tag">{other.z_m.toFixed(1)} m</span>
                {/if}
                {#if other.mount}<span class="tag">{other.mount}</span>{/if}
              </li>
            {/each}
          </ul>
        </div>
      {/if}

      {#if submitError}
        <p class="error" role="alert">{submitError}</p>
      {/if}

      <footer class="fp-modal-foot">
        {#if existingPlacement && onDelete}
          <button type="button" class="danger" onclick={handleRemove} disabled={saving}>Remove from plan</button>
        {:else}
          <span></span>
        {/if}
        <div class="fp-modal-actions">
          <button type="button" class="light" onclick={onClose} disabled={saving}>Cancel</button>
          <button type="submit" class="primary" disabled={saving || Boolean(parsedPath.error) || !recordId}>
            {saving ? 'Saving…' : existingPlacement ? 'Update placement' : 'Save placement'}
          </button>
        </div>
      </footer>
    </form>
  </div>
</div>
