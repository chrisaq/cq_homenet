<script lang="ts">
  import type { PatchPanelGroup } from '../topology';

  let {
    panels, selectedId, onOpen,
  }: {
    panels: PatchPanelGroup[];
    selectedId: string | null;
    onOpen: (id: string) => void;
  } = $props();

  let showUnused = $state(false);
</script>

<div class="subview-toolbar">
  <span class="muted">End-to-end horizontal view of patch-panel ports, wall jacks, and downstream devices.</span>
  <label><input type="checkbox" bind:checked={showUnused}> Show unlabeled / unused ports</label>
</div>

{#each panels as group (group.panel.id)}
  {@const rows = group.rows.filter(r => showUnused || r.label || r.frontLink || r.jack || r.farDevice)}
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
        <div class="panel-lane" class:is-patched={Boolean(row.frontLink)}>
          <div class="lane-cell lane-front">
            {#if row.frontLink}
              <button type="button" class="lane-pill lane-switch" class:is-chosen={selectedId === row.frontLink.port.id} onclick={() => onOpen(row.frontLink!.port.id)}>
                <strong>{row.frontLink.device.name}</strong> · {row.frontLink.port.name}
              </button>
            {:else}
              <span class="lane-empty">Unpatched front</span>
            {/if}
          </div>
          <span class="lane-wire" class:wire-active={Boolean(row.frontLink)}></span>
          <div class="lane-cell lane-port">
            <button type="button" class="lane-pill lane-jack" class:is-chosen={selectedId === row.frontPort.id} onclick={() => onOpen(row.frontPort.id)}>
              <span class="mono">#{row.portNumber}</span>
              {#if row.label}<span>{row.label}</span>{/if}
            </button>
          </div>
          <span class="lane-wire" class:wire-active={Boolean(row.jack)}></span>
          <div class="lane-cell lane-wall">
            {#if row.jack}
              <button type="button" class="lane-pill lane-room" class:is-chosen={selectedId === row.jack.id} onclick={() => onOpen(row.jack!.id)}>
                Wall jack · {row.jack.name}
              </button>
            {:else}
              <span class="lane-empty">No wall run</span>
            {/if}
          </div>
          <span class="lane-wire" class:wire-active={Boolean(row.farDevice)}></span>
          <div class="lane-cell lane-far">
            {#if row.farDevice}
              <button type="button" class="lane-pill lane-device" class:is-chosen={selectedId === row.farDevice.device.id} onclick={() => onOpen(row.farDevice!.device.id)}>
                <strong>{row.farDevice.device.name}</strong>
                {#if row.farDevice.port}<span class="muted"> · {row.farDevice.port.name}</span>{/if}
              </button>
            {:else}
              <span class="lane-empty">—</span>
            {/if}
          </div>
        </div>
      {:else}
        <p class="empty">No patch-panel terminations documented.</p>
      {/each}
    </div>
  </section>
{:else}
  <p class="empty">No patch panels documented.</p>
{/each}
