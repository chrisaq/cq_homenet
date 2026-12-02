<script lang="ts">
  import { api, date, statusTone, type Source, type Viewer } from '../api';

  let {
    sources, viewer, onRun,
  }: {
    sources: Source[];
    viewer: Viewer;
    onRun: (action: () => Promise<void>) => Promise<void>;
  } = $props();

  let showAudit = $state(false);
  let auditRows: Array<Record<string, unknown>> = $state([]);
</script>

<section class="card table-card">
  <header><h2>Collectors and imports</h2></header>
  <div class="scroll">
    <table>
      <thead>
        <tr><th>Dataset</th><th>Status</th><th>Last attempt</th><th>Published capture</th><th>Coverage</th></tr>
      </thead>
      <tbody>
        {#each sources as source (source.id)}
          <tr>
            <td class="mono">{source.id}</td>
            <td><span class="tag status-{statusTone(source.status)}">{source.status}</span></td>
            <td>{date(source.attempted_at)}</td>
            <td>{date(source.collected_at)}</td>
            <td>{source.detail || source.coverage || '—'}</td>
          </tr>
        {:else}
          <tr><td colspan="5" class="empty">No collector has run and no dataset has been imported.</td></tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>

{#if viewer.role === 'admin'}
  <section class="card table-card audit">
    <header>
      <h2>Inventory audit</h2>
      <button class="light" type="button" onclick={() => onRun(async () => {
        showAudit = !showAudit;
        if (showAudit) auditRows = await api<Array<Record<string, unknown>>>('/audit');
      })}>{showAudit ? 'Hide changes' : 'Show changes'}</button>
    </header>
    {#if showAudit}
      <div class="scroll">
        <table>
          <tbody>
            {#each auditRows as row (row.id)}
              <tr>
                <td>{date(String(row.at))}</td>
                <td>{row.actor}</td>
                <td><span class="tag">{row.action}</span></td>
                <td>
                  <details>
                    <summary>{row.subject}</summary>
                    <pre>{JSON.stringify({ before: row.before, after: row.after }, null, 2)}</pre>
                  </details>
                </td>
              </tr>
            {:else}
              <tr><td class="empty">No inventory changes yet.</td></tr>
            {/each}
          </tbody>
        </table>
      </div>
    {/if}
  </section>
{/if}
