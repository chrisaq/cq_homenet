<script lang="ts">
  import { Background, Controls, Position, SvelteFlow, SvelteFlowProvider, type Edge, type Node } from '@xyflow/svelte';
  import { untrack } from 'svelte';
  import InventoryNode from './InventoryNode.svelte';
  import GraphViewport from './components/GraphViewport.svelte';
  import ELK from 'elkjs/lib/elk.bundled.js';
  import type { MapEdge, MapNode } from './topology';

  let {
    mapNodes, mapEdges, selected, select, focusRequest = 0, layoutId = 'default',
  }: {
    mapNodes: MapNode[];
    mapEdges: MapEdge[];
    selected: string | null;
    select: (recordId: string, nodeId?: string) => void;
    focusRequest?: number;
    layoutId?: string;
  } = $props();

  let nodes = $state.raw<Node[]>([]);
  let edges = $state.raw<Edge[]>([]);
  let working = $state(true);
  let fitSignal = $state(0);
  let focusNodeId = $state<string | null>(null);
  const engine = new ELK();
  let layoutKey = '';
  let lastLayoutId = '';
  let lastFocusRequest = 0;

  function edgeStyle(tier: MapEdge['tier']): string {
    switch (tier) {
      case '10g': return 'stroke:#0f5c6e;stroke-width:3.2';
      case 'multi': return 'stroke:#1f7a8c;stroke-width:2.4';
      case '1g': return 'stroke:#527c8c;stroke-width:1.8';
      case '100m': return 'stroke:#8ea3ab;stroke-width:1.4';
      case 'planned': return 'stroke:#b7734c;stroke-width:1.8;stroke-dasharray:6 5';
      case 'lldp': return 'stroke:#7b61a8;stroke-width:1.6;stroke-dasharray:4 4';
      case 'logical': return 'stroke:#6b8b96;stroke-width:1.7';
    }
  }

  $effect(() => {
    const key = JSON.stringify([layoutId, mapNodes, mapEdges]);
    if (key === layoutKey) return;
    const current = untrack(() => selected);
    const contextChanged = lastLayoutId !== layoutId || layoutKey === '';
    let aborted = false;
    if (layoutKey === '') working = true;

    const finish = (
      positions: Map<string, { x: number; y: number }>,
      edgeHandles?: Map<string, { sourceHandle: string; targetHandle: string }>,
    ) => {
      if (aborted) return;
      layoutKey = key;
      lastLayoutId = layoutId;
      nodes = mapNodes.map((item, index) => {
        const w = item.width ?? 218;
        const h = item.height ?? 84;
        return {
          id: item.id,
          type: 'inventory',
          position: positions.get(item.id) ?? { x: (index % 4) * 255, y: Math.floor(index / 4) * 140 },
          data: {
            recordId: item.recordId,
            label: item.label,
            role: item.role,
            category: item.category,
            location: item.location,
            subtitle: item.subtitle,
            meta: item.meta,
            linkState: item.linkState,
            vlanTag: item.vlanTag,
          },
          width: w,
          height: h,
          measured: { width: w, height: h },
          handles: [
            { id: 'in', type: 'target', position: Position.Top, x: w / 2 - 3, y: -3, width: 6, height: 6 },
            { id: 'out', type: 'source', position: Position.Bottom, x: w / 2 - 3, y: h - 3, width: 6, height: 6 },
            { id: 'in-left', type: 'target', position: Position.Left, x: -3, y: h / 2 - 3, width: 6, height: 6 },
            { id: 'out-left', type: 'source', position: Position.Left, x: -3, y: h / 2 - 3, width: 6, height: 6 },
            { id: 'in-right', type: 'target', position: Position.Right, x: w - 3, y: h / 2 - 3, width: 6, height: 6 },
            { id: 'out-right', type: 'source', position: Position.Right, x: w - 3, y: h / 2 - 3, width: 6, height: 6 },
          ],
          selected: item.recordId === current || item.id === current,
          draggable: false,
        };
      });
      edges = mapEdges.map(link => {
        const custom = edgeHandles?.get(link.id);
        return {
          id: link.id,
          source: link.source,
          target: link.target,
          sourceHandle: custom?.sourceHandle ?? 'out',
          targetHandle: custom?.targetHandle ?? 'in',
          type: 'default',
          style: edgeStyle(link.tier),
          label: link.label || undefined,
          labelStyle: 'font-size:11px;font-weight:600;fill:#253d47',
          data: { record: link.recordId },
        };
      });
      working = false;
      if (contextChanged) {
        focusNodeId = null;
        fitSignal = untrack(() => fitSignal + 1);
      }
    };

    if (!mapNodes.length) {
      finish(new Map());
      return;
    }

    // For logical hub-and-spoke maps with many segments, place WAN -> Router in the center
    // with VLAN/routed segments fanning cleanly to Left and Right wings so zero edges cross cards.
    const segNodes = mapNodes.filter(n => n.id.startsWith('seg:'));
    if (layoutId === 'logical-map' && segNodes.length > 4) {
      const positions = new Map<string, { x: number; y: number }>();
      const edgeHandles = new Map<string, { sourceHandle: string; targetHandle: string }>();
      const connectedIds = new Set(mapEdges.map(e => e.target));
      const orderedSegs = [
        ...segNodes.filter(n => connectedIds.has(n.id)),
        ...segNodes.filter(n => !connectedIds.has(n.id)),
      ];
      const half = Math.ceil(orderedSegs.length / 2);
      const leftSegs = orderedSegs.slice(0, half);
      const rightSegs = orderedSegs.slice(half);
      const rowStep = 126;
      const wingHeight = Math.max(leftSegs.length, rightSegs.length) * rowStep - 18;
      const leftX = 0;
      const centerX = 390;
      const rightX = 780;

      const wan = mapNodes.find(n => n.id === 'logical:wan');
      const router = mapNodes.find(n => n.category === 'router');
      const routerY = Math.max(150, wingHeight / 2 - 52);
      if (wan) {
        positions.set(wan.id, { x: centerX, y: Math.max(0, routerY - 170) });
      }
      if (router) {
        positions.set(router.id, { x: centerX, y: routerY });
      }
      const leftOffsetY = (wingHeight - (leftSegs.length * rowStep - 18)) / 2;
      leftSegs.forEach((seg, idx) => {
        positions.set(seg.id, { x: leftX, y: leftOffsetY + idx * rowStep });
        const edge = mapEdges.find(e => e.target === seg.id);
        if (edge) edgeHandles.set(edge.id, { sourceHandle: 'out-left', targetHandle: 'in-right' });
      });
      const rightOffsetY = (wingHeight - (rightSegs.length * rowStep - 18)) / 2;
      rightSegs.forEach((seg, idx) => {
        positions.set(seg.id, { x: rightX, y: rightOffsetY + idx * rowStep });
        const edge = mapEdges.find(e => e.target === seg.id);
        if (edge) edgeHandles.set(edge.id, { sourceHandle: 'out-right', targetHandle: 'in-left' });
      });
      finish(positions, edgeHandles);
      return;
    }

    engine.layout({
      id: 'root',
      layoutOptions: {
        'elk.algorithm': 'layered',
        'elk.direction': 'DOWN',
        'elk.spacing.nodeNode': '42',
        'elk.layered.spacing.nodeNodeBetweenLayers': '86',
        'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX',
        'elk.layered.crossingMinimization.strategy': 'LAYER_SWEEP',
      },
      children: mapNodes.map(item => ({ id: item.id, width: item.width ?? 224, height: item.height ?? 106 })),
      edges: mapEdges.map(wire => ({ id: wire.id, sources: [wire.source], targets: [wire.target] })),
    }).then(layout => finish(new Map((layout.children ?? []).map(node => [node.id, { x: node.x ?? 0, y: node.y ?? 0 }]))))
      .catch(() => finish(new Map()));

    return () => { aborted = true; };
  });

  // Sync selection highlight onto existing nodes without triggering ELK layout or resetting viewport.
  $effect(() => {
    const current = selected;
    const existing = untrack(() => nodes);
    if (!existing.length) return;
    if (existing.some(node => Boolean(node.selected) !== (node.id === current || node.data?.recordId === current))) {
      nodes = existing.map(node => ({ ...node, selected: node.id === current || node.data?.recordId === current }));
    }
  });

  $effect(() => {
    const req = focusRequest;
    const current = selected;
    if (req === 0 || req === lastFocusRequest) return;
    lastFocusRequest = req;
    const match = untrack(() => nodes).find(n => n.id === current || n.data?.recordId === current);
    focusNodeId = match?.id ?? null;
    fitSignal = untrack(() => fitSignal + 1);
  });
</script>

<div class="canvas">
  {#if working}
    <div class="map-message">Laying out topology…</div>
  {:else if nodes.length === 0}
    <div class="map-message">No topology records yet.</div>
  {:else}
    <SvelteFlowProvider>
      <SvelteFlow {nodes} {edges} nodeTypes={{ inventory: InventoryNode }}
        fitView fitViewOptions={{ maxZoom: 1.05, padding: 0.14 }} minZoom={0.25} maxZoom={2.2} nodesConnectable={false}
        onnodeclick={({ node }) => select(String(node.data?.recordId || node.id), node.id)}
        onedgeclick={({ edge }) => select(String(edge.data?.record || ''))}>
        <Background patternColor="#d2dde0" gap={20} size={1.2} />
        <Controls showLock={false} />
        <GraphViewport {fitSignal} {focusNodeId} />
      </SvelteFlow>
    </SvelteFlowProvider>
  {/if}
</div>
