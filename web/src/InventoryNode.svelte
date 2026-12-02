<script lang="ts">
  import { Handle, Position, type NodeProps } from '@xyflow/svelte';
  import { vlanColor } from './topology';

  let { data, selected }: NodeProps = $props();
  const category = $derived(String(data.category || 'device'));
  const linkState = $derived(String(data.linkState || ''));
  const subtitle = $derived(String(data.subtitle || ''));
  const meta = $derived(Array.isArray(data.meta) ? (data.meta as string[]) : []);
  const vlanTag = $derived(typeof data.vlanTag === 'number' ? data.vlanTag : null);
  const borderAccent = $derived(vlanTag != null ? `border-top-color:${vlanColor(vlanTag)}` : '');
  const badgeStyle = $derived(vlanTag != null ? `background:${vlanColor(vlanTag)}18;color:${vlanColor(vlanTag)}` : '');
</script>

<div class="graph-node cat-{category}" class:chosen={selected} style={borderAccent}>
  <Handle id="in" type="target" position={Position.Top} />
  <Handle id="in-left" type="target" position={Position.Left} />
  <Handle id="in-right" type="target" position={Position.Right} />
  <div class="graph-node-meta">
    <span class="graph-node-badge" style={badgeStyle}>{data.role}</span>
    {#if data.location}<span class="graph-node-loc">{data.location}</span>{/if}
    {#if linkState}<span class="node-dot dot-{linkState}" title={linkState}></span>{/if}
  </div>
  <strong title={String(data.label)}>{data.label}</strong>
  {#if subtitle}<div class="graph-node-sub mono" title={subtitle}>{subtitle}</div>{/if}
  {#if meta.length}
    <div class="graph-node-pills">
      {#each meta as item}<span>{item}</span>{/each}
    </div>
  {/if}
  <Handle id="out" type="source" position={Position.Bottom} />
  <Handle id="out-left" type="source" position={Position.Left} />
  <Handle id="out-right" type="source" position={Position.Right} />
</div>
