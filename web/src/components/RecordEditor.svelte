<script lang="ts">
  import { untrack } from 'svelte';
  import {
    api, EDITABLE_KINDS, labelOf, PHYSICAL_KINDS, slugKey, title,
    type Entry, type RecordItem,
  } from '../api';

  let {
    initial, all, byId, onSaved, onCancel, onRun,
  }: {
    initial: RecordItem;
    all: Entry[];
    byId: Map<string, Entry>;
    onSaved: (id: string) => Promise<void>;
    onCancel: () => void;
    onRun: (action: () => Promise<void>) => Promise<void>;
  } = $props();

  const isNew = untrack(() => !initial.id);
  let name = $state(untrack(() => initial.name));
  let kind = $state(untrack(() => initial.kind));
  let notes = $state(untrack(() => String(initial.data.notes ?? '')));
  let retired = $state(untrack(() => Boolean(initial.data.retired)));
  let role = $state(untrack(() => String(initial.data.role ?? '')));
  let autoCreatePorts = $state(true);
  let cableStatus = $state(untrack(() => String(initial.data.status ?? 'documented')));
  let cableA = $state(untrack(() => initial.refs.a ?? ''));
  let cableB = $state(untrack(() => initial.refs.b ?? ''));
  let egressInterface = $state(untrack(() => initial.refs.interface ?? ''));
  let egressAddress = $state(untrack(() => Array.isArray(initial.data.nat_addresses) ? String(initial.data.nat_addresses[0] ?? '') : ''));
  let vlanTag = $state(untrack(() => initial.data.tag != null ? String(initial.data.tag) : ''));
  let networkCidr = $state(untrack(() => String(initial.data.cidr ?? '')));
  let networkGateway = $state(untrack(() => String(initial.data.documented_gateway ?? initial.data.gateway ?? '')));
  let networkVlan = $state(untrack(() => initial.refs.vlan ?? ''));
  let macsText = $state(untrack(() => Array.isArray(initial.data.macs) ? initial.data.macs.join(', ') : ''));

  const structuredDataKeys = new Set([
    'notes', 'retired', 'role', 'status', 'nat_addresses', 'tag', 'cidr', 'documented_gateway', 'macs',
  ]);
  const structuredRefKeys = new Set(['a', 'b', 'interface', 'vlan']);

  let extraDataJson = $state(untrack(() => {
    const rest = Object.fromEntries(Object.entries(initial.data).filter(([k]) => !structuredDataKeys.has(k)));
    return JSON.stringify(rest, null, 2);
  }));
  let extraRefsJson = $state(untrack(() => {
    const rest = Object.fromEntries(Object.entries(initial.refs).filter(([k]) => !structuredRefKeys.has(k)));
    return JSON.stringify(rest, null, 2);
  }));
  let jsonError = $state('');

  const generatedId = $derived(isNew && name.trim() ? `${kind}:${slugKey(name)}` : initial.id);
  const duplicateWarning = $derived(isNew && generatedId ? byId.has(generatedId) : false);

  const occupiedEndpoints = $derived.by(() => {
    const set = new Set<string>();
    for (const row of all) {
      if (row.kind !== 'cable' || row.id === initial.id || row.data.status === 'planned' || row.data.retired) continue;
      if (row.refs.a) set.add(row.refs.a);
      if (row.refs.b) set.add(row.refs.b);
    }
    return set;
  });

  const cableChoices = $derived(
    all
      .filter(item => ['port', 'jack'].includes(item.kind) && !item.data.retired)
      .sort((a, b) => labelOf(byId, a.id).localeCompare(labelOf(byId, b.id), undefined, { numeric: true })),
  );
  const routerInterfaces = $derived(all.filter(row => row.kind === 'interface' && byId.get(row.refs.device)?.data.role === 'router'));
  const vlans = $derived(all.filter(row => row.kind === 'vlan' && !row.data.retired));

  function parseJsonObject(text: string, label: string): Record<string, unknown> {
    const trimmed = text.trim();
    if (!trimmed) return {};
    let parsed: unknown;
    try {
      parsed = JSON.parse(trimmed);
    } catch (err) {
      throw new Error(`Invalid ${label} JSON: ${err instanceof Error ? err.message : 'parse error'}`);
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error(`${label} must be a JSON object`);
    }
    return parsed as Record<string, unknown>;
  }

  async function submit() {
    jsonError = '';
    if (duplicateWarning) {
      throw new Error(`Record ${generatedId} already exists. Edit it directly instead of overwriting.`);
    }
    let data: Record<string, unknown>;
    let refs: Record<string, string>;
    try {
      data = parseJsonObject(extraDataJson, 'Attributes');
      const rawRefs = parseJsonObject(extraRefsJson, 'References');
      refs = Object.fromEntries(Object.entries(rawRefs).map(([k, v]) => [k, String(v)]));
    } catch (err) {
      jsonError = err instanceof Error ? err.message : 'Invalid JSON';
      throw err;
    }

    if (kind === 'egress') {
      data = { nat_addresses: egressAddress.trim() ? [egressAddress.trim()] : [] };
      refs = { interface: egressInterface };
    } else {
      if (notes.trim()) data.notes = notes.trim();
      if (retired) data.retired = true;
      if (kind === 'device' && role.trim()) data.role = role.trim();
      if (kind === 'cable') {
        data.status = cableStatus;
        if (cableA) refs.a = cableA;
        if (cableB) refs.b = cableB;
      }
      if (kind === 'vlan' && vlanTag.trim()) {
        const tag = Number(vlanTag.trim());
        if (!Number.isInteger(tag) || tag < 1 || tag > 4094) throw new Error('VLAN tag must be an integer between 1 and 4094');
        data.tag = tag;
      }
      if (kind === 'network') {
        if (networkCidr.trim()) data.cidr = networkCidr.trim();
        if (networkGateway.trim()) data.documented_gateway = networkGateway.trim();
        if (networkVlan) refs.vlan = networkVlan;
      }
      if ((kind === 'host' || kind === 'device') && macsText.trim()) {
        data.macs = macsText.split(/[\s,]+/).map(s => s.trim()).filter(Boolean);
      }
      if ((PHYSICAL_KINDS as readonly string[]).includes(kind)) {
        delete refs.location;
        delete data.location;
      }
    }

    const id = isNew ? generatedId : initial.id;
    const payload: RecordItem = { id, kind, name: name.trim(), data, refs };
    await api('/inventory/' + id, 'PUT', payload);
    if (isNew && kind === 'device' && autoCreatePorts) {
      const slug = id.split(':', 2)[1] || slugKey(name);
      const defaultPorts = role === 'modem'
        ? [
            { name: 'lan', data: { medium: 'copper', side: 'lan' } },
            { name: 'wan', data: { medium: 'fiber', side: 'wan' } },
          ]
        : role === 'external'
          ? [{ name: 'uplink', data: { medium: 'wan' } }]
          : [];
      for (const p of defaultPorts) {
        const pid = `port:${slug}/${p.name}`;
        if (!byId.has(pid)) {
          await api('/inventory/' + pid, 'PUT', {
            id: pid,
            kind: 'port',
            name: p.name,
            data: p.data,
            refs: { device: id },
          });
        }
      }
    }
    await onSaved(id);
  }
</script>

<form onsubmit={event => { event.preventDefault(); void onRun(submit); }}>
  <label>Name
    <input bind:value={name} required>
  </label>
  <label>Record type
    <select bind:value={kind} disabled={!isNew}>
      {#each EDITABLE_KINDS as type}<option value={type}>{title(type)}</option>{/each}
    </select>
  </label>
  {#if duplicateWarning}
    <p class="error" role="alert">Record <span class="mono">{generatedId}</span> already exists. Choose a different name or edit the existing record.</p>
  {/if}

  {#if kind === 'cable'}
    <label>Status
      <select bind:value={cableStatus}>
        <option value="documented">Documented</option>
        <option value="planned">Planned</option>
      </select>
    </label>
    <label>Endpoint A
      <select bind:value={cableA} required>
        <option value="">Choose a port or jack</option>
        {#each cableChoices as row (row.id)}
          <option value={row.id}>{labelOf(byId, row.id)}{occupiedEndpoints.has(row.id) ? ' (cabled)' : ''}</option>
        {/each}
      </select>
    </label>
    <label>Endpoint B
      <select bind:value={cableB} required>
        <option value="">Choose a port or jack</option>
        {#each cableChoices as row (row.id)}
          <option value={row.id}>{labelOf(byId, row.id)}{occupiedEndpoints.has(row.id) ? ' (cabled)' : ''}</option>
        {/each}
      </select>
    </label>
  {:else if kind === 'egress'}
    <label>Outgoing interface
      <select bind:value={egressInterface} required>
        <option value="">Choose a router interface</option>
        {#each routerInterfaces as row (row.id)}
          <option value={row.id}>{labelOf(byId, row.id)}</option>
        {/each}
      </select>
    </label>
    <label>IPv4 NAT address (optional)
      <input bind:value={egressAddress} placeholder="NAT address not defined">
    </label>
  {:else}
    {#if kind === 'device'}
      <label>Role
        <select bind:value={role}>
          <option value="">Unspecified</option>
          <option value="router">Router</option>
          <option value="switch">Switch</option>
          <option value="ap">Access point</option>
          <option value="modem">Media converter / ONT</option>
          <option value="external">Remote network / ISP</option>
          <option value="unifi">UniFi</option>
        </select>
      </label>
      {#if isNew && (role === 'modem' || role === 'external')}
        <label class="checkbox-row">
          <input type="checkbox" bind:checked={autoCreatePorts}>
          {#if role === 'modem'}
            Auto-create LAN &amp; WAN ports (ready to cable)
          {:else}
            Auto-create uplink port (ready to cable)
          {/if}
        </label>
      {/if}
    {/if}
    {#if kind === 'vlan'}
      <label>VLAN tag
        <input type="number" min="1" max="4094" bind:value={vlanTag} placeholder="1–4094">
      </label>
    {/if}
    {#if kind === 'network'}
      <label>CIDR
        <input bind:value={networkCidr} placeholder="10.1.0.0/24">
      </label>
      <label>Gateway
        <input bind:value={networkGateway} placeholder="10.1.0.1">
      </label>
      <label>VLAN
        <select bind:value={networkVlan}>
          <option value="">None</option>
          {#each vlans as row (row.id)}<option value={row.id}>{row.name} ({row.data.tag ?? row.id})</option>{/each}
        </select>
      </label>
    {/if}
    {#if kind === 'host' || kind === 'device'}
      <label>MAC addresses (comma-separated)
        <input bind:value={macsText} placeholder="02:00:00:00:00:01">
      </label>
    {/if}
  {/if}

  {#if kind !== 'egress'}
    <label>Notes
      <input bind:value={notes} placeholder="Optional operational note">
    </label>
    <label class="checkbox-row">
      <input type="checkbox" bind:checked={retired}> Retired (hidden from active topology)
    </label>
    <details class="advanced-json">
      <summary>Advanced JSON attributes & references</summary>
      {#if jsonError}<p class="error" role="alert">{jsonError}</p>{/if}
      <label>Extra attributes (JSON)
        <textarea rows="5" bind:value={extraDataJson} oninput={() => { jsonError = ''; }}></textarea>
      </label>
      <label>Extra references by record ID (JSON)
        <textarea rows="3" bind:value={extraRefsJson} oninput={() => { jsonError = ''; }}></textarea>
      </label>
    </details>
  {/if}

  <div class="form-actions">
    <button class="primary" type="submit" disabled={duplicateWarning}>Save record</button>
    <button type="button" class="light" onclick={onCancel}>Cancel</button>
  </div>
</form>
