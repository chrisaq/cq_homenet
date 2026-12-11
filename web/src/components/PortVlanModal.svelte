<script lang="ts">
  import { untrack } from 'svelte';
  import {
    api, display, type Entry, type PushPlan, type PushSwitchCapability,
  } from '../api';
  import { vlanColor } from '../topology';

  export type PortVlanDraft = {
    device: string;
    deviceName: string;
    portNumber: number;
    portName: string;
    pvid: number | null;
    untagged: number[];
    tagged: number[];
    capability: PushSwitchCapability;
  };

  let {
    draft, all, onClose, onApplied,
  }: {
    draft: PortVlanDraft;
    all: Entry[];
    onClose: () => void;
    onApplied: (message: string) => Promise<void>;
  } = $props();

  const knownVlans = $derived.by(() => {
    const map = new Map<number, string>();
    map.set(1, 'LAN / INFRA');
    for (const r of all) {
      if (r.kind === 'vlan' && !r.data.retired && r.data.tag != null) {
        map.set(Number(r.data.tag), r.name);
      }
    }
    for (const v of [...draft.untagged, ...draft.tagged, ...(draft.pvid != null ? [draft.pvid] : [])]) {
      if (!map.has(v)) map.set(v, `VLAN ${v}`);
    }
    return [...map.entries()]
      .sort((a, b) => a[0] - b[0])
      .map(([tag, name]) => ({ tag, name }));
  });

  let mode = $state<'access' | 'trunk'>(untrack(() => (draft.tagged.length > 0 ? 'trunk' : 'access')));
  let accessVlan = $state<number>(untrack(() => draft.untagged[0] ?? draft.pvid ?? 1));
  let nativeVlan = $state<number | null>(untrack(() => draft.untagged[0] ?? draft.pvid ?? 1));
  let taggedSet = $state<Set<number>>(untrack(() => new Set(draft.tagged)));
  let saveToFlash = $state(true);

  let plan = $state<PushPlan | null>(null);
  let ackWarnings = $state(false);
  let allowDangerous = $state(false);
  let busy = $state(false);
  let error = $state('');

  const hasWarnings = $derived((plan?.warnings.length ?? 0) > 0);
  const hasDanger = $derived(plan?.warnings.some(w => w.severity === 'danger') ?? false);
  const canApply = $derived(
    Boolean(plan)
    && (!hasWarnings || ackWarnings)
    && (!hasDanger || allowDangerous)
    && !busy,
  );

  function toggleTagged(tag: number) {
    const next = new Set(taggedSet);
    if (next.has(tag)) next.delete(tag);
    else {
      next.add(tag);
      if (nativeVlan === tag) nativeVlan = null;
    }
    taggedSet = next;
  }

  function applyApTrunkPreset() {
    mode = 'trunk';
    nativeVlan = 1;
    const apTags = knownVlans.map(v => v.tag).filter(t => [15, 50, 60, 70, 80, 90].includes(t));
    taggedSet = new Set(apTags.length ? apTags : [15, 50, 60, 70, 80, 90]);
  }

  function applyAllTrunkPreset() {
    mode = 'trunk';
    nativeVlan = 1;
    taggedSet = new Set(knownVlans.map(v => v.tag).filter(t => t !== 1));
  }

  function buildPayload() {
    if (mode === 'access') {
      return {
        device: draft.device,
        port: draft.portNumber,
        pvid: accessVlan,
        untagged: [accessVlan],
        tagged: [] as number[],
        save: saveToFlash,
      };
    }
    const tagged = [...taggedSet].filter(t => t !== nativeVlan).sort((a, b) => a - b);
    const untagged = nativeVlan != null ? [nativeVlan] : [];
    const pvid = nativeVlan ?? tagged[0] ?? 1;
    return {
      device: draft.device,
      port: draft.portNumber,
      pvid,
      untagged,
      tagged,
      save: saveToFlash,
    };
  }

  async function previewPlan(event?: SubmitEvent) {
    event?.preventDefault();
    busy = true;
    error = '';
    plan = null;
    ackWarnings = false;
    allowDangerous = false;
    try {
      plan = await api<PushPlan>('/push/switches/port-vlan/plan', 'POST', buildPayload());
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to build switch VLAN plan';
    } finally {
      busy = false;
    }
  }

  async function applyNow() {
    if (!plan) return;
    busy = true;
    error = '';
    try {
      await api<PushPlan>(`/push/${plan.id}/apply`, 'POST', {
        fingerprint: plan.fingerprint,
        acknowledge_warnings: ackWarnings,
        allow_dangerous: allowDangerous,
      });
      await onApplied(`Updated VLANs on ${draft.deviceName} port ${draft.portName} (saved & verified).`);
      onClose();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Switch push failed';
    } finally {
      busy = false;
    }
  }
</script>

<div class="fp-modal-backdrop" role="presentation" onclick={e => { if (e.target === e.currentTarget && !busy) onClose(); }}>
  <div class="fp-modal push-modal" role="dialog" aria-modal="true" aria-label="Configure switch port VLANs">
    <div class="fp-modal-head">
      <div>
        <span class="muted small">Live switch push · {draft.capability.driver}</span>
        <h3>{draft.deviceName} · Port {draft.portName}</h3>
      </div>
      <button type="button" class="close" aria-label="Close" disabled={busy} onclick={onClose}>×</button>
    </div>

    <div class="fp-modal-body">
      {#if error}<p class="error" role="alert">{error}</p>{/if}

      {#if !plan}
        <form class="push-form" onsubmit={previewPlan}>
          <div class="pill-group" role="tablist" aria-label="Port VLAN mode">
            <button type="button" class="pill" class:active={mode === 'access'} onclick={() => { mode = 'access'; }}>
              Access port (single untagged VLAN)
            </button>
            <button type="button" class="pill" class:active={mode === 'trunk'} onclick={() => { mode = 'trunk'; }}>
              Trunk / Hybrid port (tagged VLANs)
            </button>
          </div>

          {#if mode === 'access'}
            <label>
              Access VLAN (sets PVID + untagged, clears tagged VLANs)
              <select bind:value={accessVlan}>
                {#each knownVlans as v (v.tag)}
                  <option value={v.tag}>VLAN {v.tag} · {v.name}</option>
                {/each}
              </select>
            </label>
          {:else}
            <div class="push-presets">
              <span class="muted small">Presets:</span>
              <button type="button" class="text-button small" onclick={applyApTrunkPreset}>AP trunk (U:1 + Wi-Fi VLANs)</button>
              <button type="button" class="text-button small" onclick={applyAllTrunkPreset}>Full trunk (U:1 + all VLANs)</button>
            </div>

            <label>
              Native / Untagged VLAN (PVID)
              <select
                value={nativeVlan == null ? '' : String(nativeVlan)}
                onchange={e => {
                  const raw = (e.currentTarget as HTMLSelectElement).value;
                  nativeVlan = raw ? Number(raw) : null;
                  if (nativeVlan != null && taggedSet.has(nativeVlan)) {
                    const next = new Set(taggedSet);
                    next.delete(nativeVlan);
                    taggedSet = next;
                  }
                }}
              >
                {#if draft.capability.supports_tagged_only}
                  <option value="">None (tagged-only trunk)</option>
                {/if}
                {#each knownVlans as v (v.tag)}
                  <option value={String(v.tag)}>VLAN {v.tag} · {v.name}</option>
                {/each}
              </select>
            </label>

            <div class="fp-field-section">
              <span class="fp-field-label">Tagged VLANs</span>
              <div class="push-vlan-checks">
                {#each knownVlans as v (v.tag)}
                  {@const isNative = nativeVlan === v.tag}
                  {@const checked = taggedSet.has(v.tag)}
                  <label class="push-vlan-check" class:is-native={isNative} style="border-color:{checked ? vlanColor(v.tag) : 'var(--border)'}">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={isNative}
                      onchange={() => toggleTagged(v.tag)}
                    />
                    <span style="color:{vlanColor(v.tag)}"><strong>{v.tag}</strong></span>
                    <span>{v.name}</span>
                    {#if isNative}<span class="muted small">(native)</span>{/if}
                  </label>
                {/each}
              </div>
            </div>
          {/if}

          <label class="checkbox-row">
            <input type="checkbox" bind:checked={saveToFlash} />
            Save running config to switch flash (survives reboot)
          </label>

          <div class="fp-modal-foot">
            <span class="muted small">Reads live switch state first — nothing is written yet.</span>
            <div class="fp-modal-actions">
              <button type="button" class="light" disabled={busy} onclick={onClose}>Cancel</button>
              <button type="submit" class="primary" disabled={busy}>
                {busy ? 'Reading switch…' : 'Preview live diff'}
              </button>
            </div>
          </div>
        </form>
      {:else}
        <div class="push-diff-box">
          <div class="push-diff-head">
            <strong>Planned change on {draft.deviceName} port {draft.portName}</strong>
            <span class="mono muted small">fp {plan.fingerprint.slice(0, 10)}</span>
          </div>
          <table class="push-diff-table">
            <thead>
              <tr><th>Setting</th><th>Live on switch</th><th>After push</th></tr>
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
          {#if Array.isArray(plan.desired.operations) && plan.desired.operations.length}
            <div class="push-ops small muted">
              Operations: <span class="mono">{plan.desired.operations.join(' → ')}</span>
            </div>
          {/if}
        </div>

        {#if plan.warnings.length}
          <div class="push-warnings">
            {#each plan.warnings as w (w.code + w.message)}
              <div class="push-warning sev-{w.severity}">
                <strong>{w.severity === 'danger' ? 'CRITICAL LOCKOUT RISK' : 'Warning'}:</strong> {w.message}
              </div>
            {/each}
            <label class="checkbox-row">
              <input type="checkbox" bind:checked={ackWarnings} />
              I have reviewed the warning{plan.warnings.length === 1 ? '' : 's'} above.
            </label>
            {#if hasDanger}
              <label class="checkbox-row push-danger-check">
                <input type="checkbox" bind:checked={allowDangerous} />
                Override Management VLAN 1 lockout protection (I accept the risk of losing switch access).
              </label>
            {/if}
          </div>
        {/if}

        <div class="fp-modal-foot">
          <button type="button" class="light" disabled={busy} onclick={() => { plan = null; error = ''; }}>
            ← Back to edit
          </button>
          <div class="fp-modal-actions">
            <button type="button" class="light" disabled={busy} onclick={onClose}>Cancel</button>
            <button type="button" class="primary" disabled={!canApply} onclick={applyNow}>
              {busy ? 'Applying & verifying…' : (saveToFlash ? 'Apply & Save to Switch' : 'Apply (RAM only)')}
            </button>
          </div>
        </div>
      {/if}
    </div>
  </div>
</div>
