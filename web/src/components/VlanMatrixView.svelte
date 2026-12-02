<script lang="ts">
  import type { Entry } from '../api';
  import { vlanColor, type VlanMatrixRow } from '../topology';

  let {
    switches, rows, onOpen,
  }: {
    switches: Entry[];
    rows: VlanMatrixRow[];
    onOpen: (id: string) => void;
  } = $props();
</script>

<section class="card table-card">
  <header>
    <div>
      <h2>VLAN × Switch port coverage</h2>
      <span class="muted"><strong>U</strong> = Untagged / PVID access port · <strong>T</strong> = Tagged trunk port</span>
    </div>
  </header>
  <div class="scroll">
    <table class="matrix-table">
      <thead>
        <tr>
          <th>VLAN</th>
          <th>Subnet(s)</th>
          {#each switches as sw (sw.id)}
            <th><button type="button" class="text-button" onclick={() => onOpen(sw.id)}>{sw.name}</button></th>
          {/each}
        </tr>
      </thead>
      <tbody>
        {#each rows as row (row.tag)}
          <tr>
            <td>
              <span class="vlan-chip" style="border-color:{vlanColor(row.tag)};color:{vlanColor(row.tag)}">VLAN {row.tag}</span>
              {#if row.vlanId}
                <button type="button" class="text-button" onclick={() => onOpen(row.vlanId!)}>{row.name}</button>
              {:else}
                <span>{row.name}</span>
              {/if}
            </td>
            <td class="mono muted">{row.cidrs.join(', ') || '—'}</td>
            {#each switches as sw (sw.id)}
              {@const cell = row.bySwitch.get(sw.id)}
              <td>
                {#if cell && (cell.untagged.length || cell.tagged.length)}
                  <div class="matrix-cell">
                    {#if cell.untagged.length}
                      <div class="matrix-line">
                        <span class="matrix-kind kind-u">U</span>
                        {#each cell.untagged as item (item.port.id)}
                          <button type="button" class="port-mini" onclick={() => onOpen(item.port.id)}>{item.label}</button>
                        {/each}
                      </div>
                    {/if}
                    {#if cell.tagged.length}
                      <div class="matrix-line">
                        <span class="matrix-kind kind-t">T</span>
                        {#each cell.tagged as item (item.port.id)}
                          <button type="button" class="port-mini" onclick={() => onOpen(item.port.id)}>{item.label}</button>
                        {/each}
                      </div>
                    {/if}
                  </div>
                {:else}
                  <span class="muted">—</span>
                {/if}
              </td>
            {/each}
          </tr>
        {:else}
          <tr><td colspan={switches.length + 2} class="empty">No VLAN port memberships documented yet.</td></tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>
