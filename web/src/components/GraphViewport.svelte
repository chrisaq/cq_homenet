<script lang="ts">
  import { useSvelteFlow } from '@xyflow/svelte';
  import { tick } from 'svelte';

  let { fitSignal, focusNodeId }: { fitSignal: number; focusNodeId: string | null } = $props();
  const flow = useSvelteFlow();
  let lastSignal = 0;

  $effect(() => {
    const signal = fitSignal;
    const target = focusNodeId;
    if (signal === 0 || signal === lastSignal) return;
    lastSignal = signal;
    void tick().then(() => {
      if (target && flow.getNode(target)) {
        void flow.fitView({ nodes: [{ id: target }], maxZoom: 1.15, duration: 220 });
      } else {
        void flow.fitView({ maxZoom: 1.1, duration: 180 });
      }
    });
  });
</script>
