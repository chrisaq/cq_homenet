<script lang="ts">
  import { untrack } from 'svelte';
  import {
    api, display, type Entry, type NextIpSuggestion, type PushPlan,
  } from '../api';

  export type OpnsenseHostDraft = {
    action: 'create' | 'update' | 'delete';
    uuid?: string;
    host: string;
    domain: string;
    ip: string;
    hwaddr: string;
    descr: string;
    initialNetworkId?: string;
    observedIp?: string | null;
    vendor?: string | null;
    locallyAdministered?: boolean;
  };

  let {
    draft, all, defaultDomain, onClose, onApplied,
  }: {
    draft: OpnsenseHostDraft;
    all: Entry[];
    defaultDomain: string;
    onClose: () => void;
    onApplied: (message: string) => Promise<void>;
  } = $props();

  let action = $state<'create' | 'update' | 'delete'>(untrack(() => draft.action));
  let uuid = $state(untrack(() => draft.uuid ?? ''));
  let host = $state(untrack(() => draft.host));
  let domain = $state(untrack(() => draft.domain || defaultDomain || 'int.kotelett.no'));
  let ip = $state(untrack(() => draft.ip));
  let hwaddr = $state(untrack(() => draft.hwaddr));
  let descr = $state(untrack(() => draft.descr));
  let selectedNetworkId = $state(untrack(() => draft.initialNetworkId ?? ''));

  let suggestion = $state<NextIpSuggestion | null>(null);
  let suggesting = $state(false);
  let plan = $state<PushPlan | null>(null);
  let ackWarnings = $state(false);
  let busy = $state(false);
  let error = $state('');

  const ipv4Networks = $derived.by(() => {
    const vlansById = new Map(all.filter(r => r.kind === 'vlan').map(r => [r.id, r]));
    return all
      .filter(r => r.kind === 'network' && !r.data.retired && typeof r.data.cidr === 'string' && r.data.cidr.includes('.'))
      .filter(r => !r.data.cidr || !String(r.data.cidr).startsWith('88.'))
      .map(net => {
        const vlan = net.refs.vlan ? vlansById.get(net.refs.vlan) : undefined;
        const label = vlan ? `VLAN ${vlan.data.tag} · ${vlan.name} (${net.data.cidr})` : `${net.name} (${net.data.cidr})`;
        return { id: net.id, cidr: String(net.data.cidr), label };
      })
      .sort((a, b) => a.label.localeCompare(b.label, undefined, { numeric: true }));
  });

  const hasWarnings = $derived((plan?.warnings.length ?? 0) > 0);
  const canApply = $derived(Boolean(plan) && (!hasWarnings || ackWarnings) && !busy);

  async function fetchSuggestion(networkId: string, applyIp = true) {
    if (!networkId) return;
    suggesting = true;
    error = '';
    try {
      const res = await api<NextIpSuggestion>('/push/opnsense/next-ip?network_id=' + encodeURIComponent(networkId));
      suggestion = res;
      if (applyIp && res.suggested_ip) ip = res.suggested_ip;
    } catch (err) {
      error = err instanceof Error ? err.message : 'Could not suggest IP';
    } finally {
      suggesting = false;
    }
  }

  $effect(() => {
    // On initial create when an initial network was inferred and no static IP was prefilled, suggest a free static IP
    if (action === 'create' && selectedNetworkId && !ip && !suggestion) {
      void fetchSuggestion(selectedNetworkId, true);
    }
  });

  async function previewPlan(event?: SubmitEvent) {
    event?.preventDefault();
    busy = true;
    error = '';
    plan = null;
    ackWarnings = false;
    try {
      plan = await api<PushPlan>('/push/opnsense/hosts/plan', 'POST', {
        action,
        uuid: uuid || null,
        host: host.trim(),
        domain: domain.trim(),
        ip: ip.trim(),
        hwaddr: hwaddr.trim(),
        descr: descr.trim(),
      });
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to build OPNsense plan';
    } finally {
      busy = false;
    }
  }

  async function applyNow() {
    if (!plan) return;
    busy = true;
    error = '';
    try {
      const applied = await api<PushPlan>(`/push/${plan.id}/apply`, 'POST', {
        fingerprint: plan.fingerprint,
        acknowledge_warnings: ackWarnings,
        allow_dangerous: false,
      });
      const fqdn = action === 'delete'
        ? `${plan.before.host ?? 'host'}.${plan.before.domain ?? ''}`
        : `${applied.after?.host ?? host}.${applied.after?.domain ?? domain}`;
      const verb = action === 'create' ? 'Registered' : action === 'update' ? 'Updated' : 'Deleted';
      await onApplied(`${verb} ${fqdn} on OPNsense Dnsmasq and refreshed inventory.`);
      onClose();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Push failed';
    } finally {
      busy = false;
    }
  }
</script>

<div class="fp-modal-backdrop" role="presentation" onclick={e => { if (e.target === e.currentTarget && !busy) onClose(); }}>
  <div class="fp-modal push-modal" role="dialog" aria-modal="true" aria-label="OPNsense Dnsmasq host">
    <div class="fp-modal-head">
      <div>
        <span class="muted small">OPNsense Dnsmasq push</span>
        <h3>
          {#if action === 'create'}Register host in OPNsense
          {:else if action === 'update'}Edit OPNsense Dnsmasq host
          {:else}Delete OPNsense Dnsmasq host{/if}
        </h3>
      </div>
      <button type="button" class="close" aria-label="Close" disabled={busy} onclick={onClose}>×</button>
    </div>

    <div class="fp-modal-body">
      {#if error}<p class="error" role="alert">{error}</p>{/if}

      {#if !plan}
        {#if draft.vendor || draft.locallyAdministered}
          <div class="fp-selected-device">
            <span class="mono">{hwaddr || '—'}</span>
            {#if draft.vendor}<span class="tag">{draft.vendor}</span>{/if}
            {#if draft.locallyAdministered}
              <span class="tag status-warn">Private / Randomized MAC</span>
            {/if}
          </div>
        {/if}

        <form class="push-form" onsubmit={previewPlan}>
          {#if action === 'delete'}
            <p>
              This will generate a live diff to remove
              <strong class="mono">{host}.{domain}</strong> (<span class="mono">{ip}</span>)
              from OPNsense Dnsmasq and reconfigure the service.
            </p>
          {:else}
            {#if action === 'create'}
              <label>
                Target VLAN / Subnet (for next free static IP)
                <div class="fp-leaf-row">
                  <select
                    bind:value={selectedNetworkId}
                    onchange={() => { if (selectedNetworkId) void fetchSuggestion(selectedNetworkId, true); }}
                  >
                    <option value="">Choose subnet to suggest IP…</option>
                    {#each ipv4Networks as net (net.id)}
                      <option value={net.id}>{net.label}</option>
                    {/each}
                  </select>
                  <button
                    type="button"
                    class="light"
                    disabled={!selectedNetworkId || suggesting}
                    onclick={() => void fetchSuggestion(selectedNetworkId, true)}
                  >
                    {suggesting ? '…' : 'Suggest IP'}
                  </button>
                </div>
              </label>
              {#if suggestion}
                <p class="small muted">
                  {#if suggestion.suggested_ip}
                    Suggested <span class="mono">{suggestion.suggested_ip}</span>
                    {#if suggestion.pools.length}
                      (DHCP pool: {suggestion.pools.map(p => `${p.start}–${p.end}`).join(', ')})
                    {/if}
                  {:else}
                    No free IP found in {suggestion.cidr}.
                  {/if}
                </p>
              {/if}
            {/if}

            <div class="fp-grid-2">
              <label>
                Hostname
                <input bind:value={host} placeholder="esp32-livingroom" required />
              </label>
              <label>
                Domain
                <input bind:value={domain} placeholder="int.kotelett.no" required />
              </label>
            </div>

            <div class="fp-grid-2">
              <label>
                IP address
                <input class="mono" bind:value={ip} placeholder="10.1.50.22" required />
                {#if draft.observedIp && draft.observedIp !== ip}
                  <button type="button" class="text-button small" onclick={() => { ip = draft.observedIp!; }}>
                    Use currently observed IP ({draft.observedIp})
                  </button>
                {/if}
              </label>
              <label>
                MAC address (optional for DNS-only)
                <input class="mono" bind:value={hwaddr} placeholder="aa:bb:cc:dd:ee:ff" />
              </label>
            </div>

            <label>
              Description (optional)
              <input bind:value={descr} placeholder="Livingroom temperature sensor" />
            </label>
          {/if}

          <div class="fp-modal-foot">
            <span class="muted small">Reads live OPNsense state first — nothing is written yet.</span>
            <div class="fp-modal-actions">
              <button type="button" class="light" disabled={busy} onclick={onClose}>Cancel</button>
              <button type="submit" class="primary" disabled={busy}>
                {busy ? 'Checking OPNsense…' : 'Preview live diff'}
              </button>
            </div>
          </div>
        </form>
      {:else}
        <div class="push-diff-box">
          <div class="push-diff-head">
            <strong>Planned OPNsense Dnsmasq change ({plan.action})</strong>
            <span class="mono muted small">fp {plan.fingerprint.slice(0, 10)}</span>
          </div>
          <table class="push-diff-table">
            <thead>
              <tr><th>Field</th><th>Current on OPNsense</th><th>After push</th></tr>
            </thead>
            <tbody>
              {#each plan.diff as row (row.field)}
                <tr>
                  <td class="mono">{row.field}</td>
                  <td class="mono muted">{display(row.before)}</td>
                  <td class="mono"><strong>{display(row.after)}</strong></td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>

        {#if plan.warnings.length}
          <div class="push-warnings">
            {#each plan.warnings as w (w.code + w.message)}
              <div class="push-warning sev-{w.severity}">
                <strong>{w.severity === 'danger' ? 'Danger' : 'Warning'}:</strong> {w.message}
              </div>
            {/each}
            <label class="checkbox-row">
              <input type="checkbox" bind:checked={ackWarnings} />
              I have reviewed the warning{plan.warnings.length === 1 ? '' : 's'} above and want to proceed.
            </label>
          </div>
        {/if}

        <div class="fp-modal-foot">
          <button type="button" class="light" disabled={busy} onclick={() => { plan = null; error = ''; }}>
            ← Back to edit
          </button>
          <div class="fp-modal-actions">
            <button type="button" class="light" disabled={busy} onclick={onClose}>Cancel</button>
            <button type="button" class="primary" disabled={!canApply} onclick={applyNow}>
              {busy ? 'Pushing & verifying…' : 'Push & Reconfigure OPNsense'}
            </button>
          </div>
        </div>
      {/if}
    </div>
  </div>
</div>
