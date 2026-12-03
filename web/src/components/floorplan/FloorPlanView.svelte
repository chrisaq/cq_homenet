<script lang="ts">
  import {
    api, nodeCategory, title,
    type Entry, type Link, type Viewer,
  } from '../../api';
  import type {
    Building, DevicePlacement, FloorPlanSnapshot, Level, LocationTreeNode,
    MountKind, PlacedItem, Point2D, SitePlan, Zone,
  } from '../../siteplan/schema.ts';
  import {
    buildLocationTree, createBlankSitePlan, createSampleSitePlan,
    effectiveLevelFootprint, floorLabel, resolveZonePaths, validateSitePlan,
  } from '../../siteplan/schema.ts';
  import {
    buildingBounds, clusterPlacedItems, distanceM, formatLengthM,
    localToSite, pointInPolygon, polygonAreaM2, polygonCentroid, resolveOverlappingZones,
    siteToLocal, type PlacementCluster,
  } from '../../siteplan/geometry.ts';
  import {
    decomposeWall, exportSitePlanSvg, pinColor, polygonPointsAttr,
    wallColor, ZONE_STYLES,
  } from '../../siteplan/svg.ts';
  import FloorPlanEditor from './FloorPlanEditor.svelte';
  import PlacementModal from './PlacementModal.svelte';

  let {
    floorplan,
    all,
    byId,
    links,
    viewer,
    focusRecordId = null,
    onOpenRecord,
    onReloadAll,
    onRun,
    onNotice,
  }: {
    floorplan: FloorPlanSnapshot | null;
    all: Entry[];
    byId: Map<string, Entry>;
    links: Link[];
    viewer: Viewer;
    focusRecordId?: string | null;
    onOpenRecord: (id: string) => void;
    onReloadAll: () => Promise<void>;
    onRun: (action: () => Promise<void>) => Promise<void>;
    onNotice: (message: string) => void;
  } = $props();

  const plan = $derived(floorplan?.plan ?? null);
  const placements = $derived(floorplan?.placements ?? []);

  // View state
  let editMode = $state(false);
  let scope = $state<string>('overview'); // 'overview' | building.id
  let activeOrdinal = $state<number>(0);
  let activeLevelId = $state<string | null>(null);
  let showDimensions = $state(true);
  let showZones = $state(true);
  let showCables = $state(true);
  let showOnionSkin = $state(false);
  let searchQuery = $state('');
  let sidebarTab = $state<'tree' | 'devices'>('tree');
  let highlightedRecordId = $state<string | null>(null);
  let highlightedZoneId = $state<string | null>(null);
  let confirmDeletePlan = $state(false);
  let deletingPlan = $state(false);

  // Interactive placement / popover state
  let placingRecordId = $state<string | null>(null);
  let pickSpotMode = $state(false);
  let placementModal = $state<{
    levelId: string;
    xM: number;
    yM: number;
    recordId: string | null;
    existing: DevicePlacement | null;
  } | null>(null);
  let activeCluster = $state<{ cluster: PlacementCluster; screenX: number; screenY: number } | null>(null);

  // Canvas viewport & pan/zoom
  let svgEl: SVGSVGElement | undefined = $state();
  let containerEl: HTMLElement | undefined = $state();
  let view = $state({ x: -1.5, y: -1.5, w: 33, h: 25 });
  let cursorM = $state<Point2D | null>(null);
  let panState = $state<{ startClient: Point2D; startView: { x: number; y: number }; moved: boolean } | null>(null);

  // Build PlacedItem[] enriched with record metadata
  const placedItems = $derived.by((): PlacedItem[] => {
    return placements.map(p => {
      const rec = byId.get(p.record_id);
      const rawStatus = String(rec?.data.status ?? '').toLowerCase();
      const status: PlacedItem['status'] = ['up', 'online', 'link up', 'connected'].includes(rawStatus)
        ? 'up'
        : ['down', 'offline', 'link down'].includes(rawStatus)
          ? 'down'
          : 'unknown';
      return {
        id: p.record_id,
        label: rec?.name ?? p.record_id,
        kind: rec?.kind ?? 'device',
        role: rec ? nodeCategory(rec) : 'device',
        status,
        ip: typeof rec?.data.ip === 'string' ? rec.data.ip : null,
        level_id: p.level_id,
        x_m: p.x_m,
        y_m: p.y_m,
        z_m: p.z_m,
        mount: p.mount,
        location_path: p.location_path,
        location_segments: p.location_segments,
      };
    });
  });

  const placementByRecord = $derived(new Map<string, DevicePlacement>(placements.map(p => [p.record_id, p])));
  const buildingById = $derived(new Map<string, Building>((plan?.buildings ?? []).map(b => [b.id, b])));
  const levelById = $derived(new Map<string, Level>((plan?.levels ?? []).map(l => [l.id, l])));

  const outdoorLevel = $derived(plan?.levels.find(l => !l.building_id) ?? null);

  // Available story ordinals across all buildings (sorted top floor first)
  const storyOrdinals = $derived.by(() => {
    if (!plan) return [] as number[];
    const set = new Set<number>();
    for (const lvl of plan.levels) {
      if (lvl.building_id) set.add(lvl.ordinal);
    }
    return [...set].sort((a, b) => b - a);
  });

  // Levels for the currently selected building (sorted top floor first)
  const scopedLevels = $derived.by(() => {
    if (!plan || scope === 'overview') return [] as Level[];
    return plan.levels
      .filter(l => l.building_id === scope)
      .sort((a, b) => b.ordinal - a.ordinal);
  });

  const currentLevel = $derived.by((): Level | null => {
    if (!plan) return null;
    if (scope === 'overview') return outdoorLevel;
    return scopedLevels.find(l => l.id === activeLevelId)
      ?? scopedLevels.find(l => l.ordinal === activeOrdinal)
      ?? scopedLevels[0]
      ?? null;
  });

  // Level directly below currentLevel (for Onion-skin ghost overlay)
  const belowLevel = $derived.by((): Level | null => {
    if (!plan || !currentLevel || !currentLevel.building_id) return null;
    const candidates = plan.levels
      .filter(l => l.building_id === currentLevel.building_id && l.ordinal < currentLevel.ordinal)
      .sort((a, b) => b.ordinal - a.ordinal);
    return candidates[0] ?? null;
  });

  // Compute viewBox bounds for the active scope
  function fitToView() {
    if (!plan) return;
    if (scope === 'overview') {
      view = { x: -1.6, y: -1.8, w: plan.site.width_m + 3.2, h: plan.site.height_m + 3.4 };
    } else {
      const bld = buildingById.get(scope);
      if (bld) {
        const b = buildingBounds(bld);
        view = { x: b.minX - 1.4, y: b.minY - 1.4, w: Math.max(6, b.width + 2.8), h: Math.max(5, b.height + 2.8) };
      }
    }
  }

  // Fit whenever plan first loads or scope changes
  $effect(() => {
    if (!plan) return;
    void scope;
    fitToView();
  });

  // Keep activeOrdinal valid if stories are deleted
  $effect(() => {
    if (storyOrdinals.length > 0 && !storyOrdinals.includes(activeOrdinal)) {
      activeOrdinal = storyOrdinals.includes(0) ? 0 : storyOrdinals[0];
    }
  });

  // Sync activeLevelId when switching building or story
  $effect(() => {
    if (scope !== 'overview' && scopedLevels.length) {
      if (!scopedLevels.some(l => l.id === activeLevelId)) {
        activeLevelId = scopedLevels.find(l => l.ordinal === activeOrdinal)?.id ?? scopedLevels[0].id;
      }
    }
  });

  // Handle external focus request (e.g., "Show on floor plan" from RecordDrawer)
  $effect(() => {
    if (!focusRecordId || !plan) return;
    const p = placementByRecord.get(focusRecordId);
    if (p) {
      focusPlacement(p);
    }
  });

  function focusPlacement(p: DevicePlacement) {
    const lvl = levelById.get(p.level_id);
    if (!lvl) return;
    highlightedRecordId = p.record_id;
    highlightedZoneId = null;
    activeCluster = null;
    if (lvl.building_id) {
      scope = lvl.building_id;
      activeLevelId = lvl.id;
      activeOrdinal = lvl.ordinal;
      view = { x: p.x_m - 4, y: p.y_m - 3, w: 8, h: 6 };
    } else {
      scope = 'overview';
      view = { x: p.x_m - 6, y: p.y_m - 4.5, w: 12, h: 9 };
    }
  }

  function focusZone(zone: Zone) {
    const lvl = levelById.get(zone.level_id);
    if (!lvl) return;
    highlightedZoneId = zone.id;
    highlightedRecordId = null;
    activeCluster = null;
    const [cx, cy] = polygonCentroid(zone.polygon);
    if (lvl.building_id) {
      scope = lvl.building_id;
      activeLevelId = lvl.id;
      activeOrdinal = lvl.ordinal;
      view = { x: cx - 4.5, y: cy - 3.5, w: 9, h: 7 };
    } else {
      scope = 'overview';
      view = { x: cx - 7, y: cy - 5, w: 14, h: 10 };
    }
  }

  // Convert coordinates
  function clientToWorld(clientX: number, clientY: number): Point2D {
    if (!svgEl) return [0, 0];
    const rect = svgEl.getBoundingClientRect();
    const scale = Math.max(view.w / rect.width, view.h / rect.height);
    const renderedW = view.w / scale;
    const renderedH = view.h / scale;
    const padX = (rect.width - renderedW) / 2;
    const padY = (rect.height - renderedH) / 2;
    return [
      view.x + (clientX - rect.left - padX) * scale,
      view.y + (clientY - rect.top - padY) * scale,
    ];
  }

  function handleWheel(event: WheelEvent) {
    event.preventDefault();
    activeCluster = null;
    const factor = event.deltaY > 0 ? 1.14 : 0.88;
    const [mx, my] = clientToWorld(event.clientX, event.clientY);
    const nextW = Math.max(2.5, Math.min(90, view.w * factor));
    const nextH = Math.max(2, Math.min(70, view.h * factor));
    const rx = (mx - view.x) / view.w;
    const ry = (my - view.y) / view.h;
    view = { x: mx - rx * nextW, y: my - ry * nextH, w: nextW, h: nextH };
  }

  function zoomBy(factor: number) {
    const cx = view.x + view.w / 2;
    const cy = view.y + view.h / 2;
    const nextW = Math.max(2.5, Math.min(90, view.w * factor));
    const nextH = Math.max(2, Math.min(70, view.h * factor));
    view = { x: cx - nextW / 2, y: cy - nextH / 2, w: nextW, h: nextH };
  }

  function resolveClickTarget(worldPt: Point2D): { levelId: string; xM: number; yM: number } | null {
    if (!plan) return null;
    if (scope !== 'overview' && currentLevel) {
      return { levelId: currentLevel.id, xM: worldPt[0], yM: worldPt[1] };
    }
    // In Property Overview: check if click lands inside an active building's floor polygon footprint
    for (const bld of plan.buildings) {
      const local = siteToLocal(worldPt, bld);
      const match = buildingActiveLevel(bld);
      const fp = match ? effectiveLevelFootprint(match, bld) : null;
      if (match && fp && pointInPolygon(local, fp)) {
        return { levelId: match.id, xM: local[0], yM: local[1] };
      }
    }
    if (outdoorLevel) {
      return { levelId: outdoorLevel.id, xM: worldPt[0], yM: worldPt[1] };
    }
    return null;
  }

  function handlePointerDown(event: PointerEvent) {
    if (event.button !== 0) return;
    if (pickSpotMode && plan) {
      const pt = clientToWorld(event.clientX, event.clientY);
      const target = resolveClickTarget(pt);
      if (target) {
        placementModal = {
          levelId: target.levelId,
          xM: target.xM,
          yM: target.yM,
          recordId: placingRecordId,
          existing: placingRecordId ? (placementByRecord.get(placingRecordId) ?? null) : null,
        };
        pickSpotMode = false;
        placingRecordId = null;
      }
      return;
    }
    panState = { startClient: [event.clientX, event.clientY], startView: { x: view.x, y: view.y }, moved: false };
    (event.currentTarget as Element).setPointerCapture(event.pointerId);
  }

  function handlePointerMove(event: PointerEvent) {
    cursorM = clientToWorld(event.clientX, event.clientY);
    if (!panState || !svgEl) return;
    const dxPx = event.clientX - panState.startClient[0];
    const dyPx = event.clientY - panState.startClient[1];
    if (Math.hypot(dxPx, dyPx) > 3) {
      panState.moved = true;
      activeCluster = null;
    }
    const rect = svgEl.getBoundingClientRect();
    const scale = Math.max(view.w / rect.width, view.h / rect.height);
    view = {
      ...view,
      x: panState.startView.x - dxPx * scale,
      y: panState.startView.y - dyPx * scale,
    };
  }

  function handlePointerUp() {
    if (panState && !panState.moved) {
      activeCluster = null;
    }
    panState = null;
  }

  // Hover zone readout during click-to-place mode
  const hoverPlaceHint = $derived.by(() => {
    if (!pickSpotMode || !cursorM || !plan) return '';
    const target = resolveClickTarget(cursorM);
    if (!target) return '';
    const zones = resolveOverlappingZones(plan, target.levelId, target.xM, target.yM);
    if (zones.length > 0) {
      const extra = zones.length > 1 ? ` (+${zones.length - 1} overlapping)` : '';
      return `${zones[0].dotted}${extra}`;
    }
    return levelById.get(target.levelId)?.path_prefix.join('.') ?? '';
  });

  // Build documented cable segments between placed devices
  type CableOverlayEdge = {
    id: string;
    a: Point2D;
    b: Point2D;
    crossLevel: boolean;
    label: string;
  };

  function resolveOwnerId(id: string): string {
    const rec = byId.get(id);
    if (!rec) return id;
    if (rec.kind === 'port' || rec.kind === 'jack') {
      return rec.refs.device || rec.refs.panel || rec.id;
    }
    return rec.id;
  }

  const cableOverlay = $derived.by((): CableOverlayEdge[] => {
    if (!plan || !showCables) return [];
    const seen = new Set<string>();
    const out: CableOverlayEdge[] = [];

    const itemWorldPos = (item: PlacedItem): Point2D | null => {
      if (scope !== 'overview') {
        return item.level_id === currentLevel?.id ? [item.x_m, item.y_m] : null;
      }
      const lvl = levelById.get(item.level_id);
      if (!lvl) return null;
      if (!lvl.building_id) return [item.x_m, item.y_m];
      if (lvl.ordinal !== activeOrdinal) return null;
      const bld = buildingById.get(lvl.building_id);
      return bld ? localToSite([item.x_m, item.y_m], bld) : null;
    };

    const placedById = new Map(placedItems.map(i => [i.id, i]));

    for (const link of links) {
      if (!['cable', 'lldp', 'uplink'].includes(link.relation)) continue;
      const srcId = resolveOwnerId(link.source);
      const tgtId = resolveOwnerId(link.target);
      if (srcId === tgtId) continue;
      const key = [srcId, tgtId].sort().join('::');
      if (seen.has(key)) continue;
      const src = placedById.get(srcId);
      const tgt = placedById.get(tgtId);
      if (!src || !tgt) continue;
      const a = itemWorldPos(src);
      const b = itemWorldPos(tgt);
      if (!a || !b) continue;
      seen.add(key);
      out.push({
        id: key,
        a,
        b,
        crossLevel: src.level_id !== tgt.level_id,
        label: `${src.label} ↔ ${tgt.label}`,
      });
    }
    return out;
  });

  // Clusters for current view
  const visibleClusters = $derived.by((): Array<{ cluster: PlacementCluster; displayPos: Point2D }> => {
    if (!plan) return [];
    if (scope !== 'overview') {
      if (!currentLevel) return [];
      const levelItems = placedItems.filter(i => i.level_id === currentLevel.id);
      return clusterPlacedItems(levelItems, 0.42).map(c => ({ cluster: c, displayPos: [c.x_m, c.y_m] }));
    }
    // Property overview: outdoor clusters + each building's active-ordinal clusters transformed to site coords
    const result: Array<{ cluster: PlacementCluster; displayPos: Point2D }> = [];
    if (outdoorLevel) {
      const outItems = placedItems.filter(i => i.level_id === outdoorLevel.id);
      for (const c of clusterPlacedItems(outItems, 0.55)) {
        result.push({ cluster: c, displayPos: [c.x_m, c.y_m] });
      }
    }
    for (const bld of plan.buildings) {
      const lvl = buildingActiveLevel(bld);
      if (!lvl) continue;
      const bItems = placedItems.filter(i => i.level_id === lvl.id);
      for (const c of clusterPlacedItems(bItems, 0.45)) {
        result.push({ cluster: c, displayPos: localToSite([c.x_m, c.y_m], bld) });
      }
    }
    return result;
  });

  // Dynamic metric scale bar calculation
  const scaleBar = $derived.by(() => {
    const targetMeters = view.w * 0.16;
    const niceSteps = [0.5, 1, 2, 5, 10, 20];
    const meters = niceSteps.find(s => s >= targetMeters) ?? 10;
    const pct = Math.min(28, Math.max(8, (meters / view.w) * 100));
    return { meters, pct };
  });

  // Location tree & device lists
  const locationTree = $derived(plan ? buildLocationTree(plan, placedItems) : []);
  const resolvedZones = $derived(plan ? resolveZonePaths(plan) : new Map());

  const placeableDevices = $derived(
    all
      .filter(e => !e.data.retired && ['device', 'host', 'panel', 'jack'].includes(e.kind))
      .sort((a, b) => a.name.localeCompare(b.name)),
  );
  const unplacedDevices = $derived(placeableDevices.filter(d => !placementByRecord.has(d.id)));

  // Search results (zones + placed devices)
  const searchResults = $derived.by(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q || !plan) return [] as Array<{ type: 'device' | 'zone'; id: string; title: string; subtitle: string }>;
    const res: Array<{ type: 'device' | 'zone'; id: string; title: string; subtitle: string }> = [];
    for (const item of placedItems) {
      if (item.label.toLowerCase().includes(q) || item.location_path.toLowerCase().includes(q)) {
        res.push({ type: 'device', id: item.id, title: item.label, subtitle: item.location_path });
      }
    }
    for (const z of plan.zones) {
      const dotted = resolvedZones.get(z.id)?.dotted ?? z.slug;
      if (z.name.toLowerCase().includes(q) || dotted.toLowerCase().includes(q)) {
        res.push({ type: 'zone', id: z.id, title: z.name, subtitle: dotted });
      }
    }
    return res.slice(0, 10);
  });

  function openCluster(cluster: PlacementCluster, event: MouseEvent) {
    event.stopPropagation();
    if (!containerEl) return;
    const rect = containerEl.getBoundingClientRect();
    const screenX = Math.max(12, Math.min(rect.width - 364, event.clientX - rect.left + 12));
    const screenY = Math.max(12, Math.min(rect.height - 320, event.clientY - rect.top - 24));
    activeCluster = { cluster, screenX, screenY };
  }

  function storyLabel(ordinal: number): string {
    return floorLabel(ordinal);
  }

  function pinGlyph(item: PlacedItem): string {
    switch (item.role.toLowerCase()) {
      case 'router': return 'R';
      case 'switch': return 'S';
      case 'ap': return 'W';
      case 'panel': return 'P';
      case 'jack': return 'J';
      case 'host': return 'H';
      default: return item.label.slice(0, 1).toUpperCase() || 'D';
    }
  }

  async function savePlanToServer(nextPlan: SitePlan) {
    await api('/floorplan', 'PUT', nextPlan);
    await onReloadAll();
    onNotice('Floor plan saved.');
  }

  async function initializePlan(template: 'sample' | 'blank') {
    await onRun(async () => {
      const created = template === 'sample' ? createSampleSitePlan() : createBlankSitePlan();
      await savePlanToServer(created);
      scope = 'overview';
      if (template === 'blank') editMode = true;
    });
  }

  function exportJson() {
    if (!plan) return;
    const blob = new Blob([JSON.stringify(plan, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${plan.name.toLowerCase().replace(/[^a-z0-9]+/g, '-') || 'property'}.siteplan.v1.json`;
    a.click();
    URL.revokeObjectURL(url);
  }

  function exportSvg() {
    if (!plan) return;
    const svg = exportSitePlanSvg(plan, placedItems, {
      levelId: scope === 'overview' ? null : currentLevel?.id ?? null,
      ordinal: activeOrdinal,
      showDimensions,
    });
    const blob = new Blob([svg], { type: 'image/svg+xml' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${plan.name.toLowerCase().replace(/[^a-z0-9]+/g, '-') || 'property'}-floorplan.svg`;
    a.click();
    URL.revokeObjectURL(url);
  }

  function handleImportJson(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    void onRun(async () => {
      const text = await file.text();
      const parsed = JSON.parse(text) as SitePlan;
      const errs = validateSitePlan(parsed);
      if (errs.length) throw new Error(errs[0]);
      await savePlanToServer(parsed);
      scope = 'overview';
    });
  }

  async function handleSavePlacement(
    recordId: string,
    body: {
      level_id: string; x_m: number; y_m: number; z_m: number | null;
      mount: MountKind | null; location_segments: string[];
    },
  ) {
    await api('/placements/' + encodeURIComponent(recordId), 'PUT', body);
    placementModal = null;
    activeCluster = null;
    await onReloadAll();
    highlightedRecordId = recordId;
    onNotice(`Placed at ${body.location_segments.join('.')}.`);
  }

  async function handleDeletePlacement(recordId: string) {
    await api('/placements/' + encodeURIComponent(recordId), 'DELETE');
    placementModal = null;
    activeCluster = null;
    await onReloadAll();
    onNotice('Removed device from floor plan.');
  }

  function countTreeItems(node: LocationTreeNode): number {
    return node.itemIds.length + node.children.reduce((acc, ch) => acc + countTreeItems(ch), 0);
  }

  async function handleDeletePlan() {
    deletingPlan = true;
    try {
      await onRun(async () => {
        await api('/floorplan', 'DELETE');
        confirmDeletePlan = false;
        editMode = false;
        scope = 'overview';
        activeOrdinal = 0;
        activeLevelId = null;
        activeCluster = null;
        await onReloadAll();
        onNotice('Floor plan deleted.');
      });
    } finally {
      deletingPlan = false;
    }
  }

  function buildingActiveLevel(bld: Building): Level | undefined {
    if (!plan) return undefined;
    return plan.levels.find(l => l.building_id === bld.id && l.ordinal === activeOrdinal);
  }

  function buildingMissingFloorSummary(bld: Building): string {
    if (!plan) return 'No floor';
    const bLevels = plan.levels
      .filter(l => l.building_id === bld.id)
      .sort((a, b) => a.ordinal - b.ordinal);
    if (!bLevels.length) return 'No floors';
    if (bLevels.length === 1) return `${floorLabel(bLevels[0].ordinal)} only`;
    return `${floorLabel(bLevels[0].ordinal)}–${floorLabel(bLevels[bLevels.length - 1].ordinal)}`;
  }
</script>

{#snippet renderLevelGeometry(lvl: Level, ghost: boolean, showDims: boolean, boundsCenter: Point2D | null)}
  {#if plan}
    {@const zones = plan.zones.filter(z => z.level_id === lvl.id)}
    {@const walls = plan.walls.filter(w => w.level_id === lvl.id)}
    {@const fixtures = plan.fixtures.filter(f => f.level_id === lvl.id)}
    {@const baseZones = zones.filter(z => !z.parent_id && z.kind !== 'custom' && z.kind !== 'outdoor')}
    {@const overlayZones = zones.filter(z => !z.parent_id && (z.kind === 'custom' || z.kind === 'outdoor'))}
    {@const nestedZones = zones.filter(z => Boolean(z.parent_id))}
    <g opacity={ghost ? 0.16 : 1} pointer-events={ghost ? 'none' : undefined}>
      {#if showZones}
        {#each [...baseZones, ...nestedZones, ...overlayZones] as zone (zone.id)}
          {@const st = ZONE_STYLES[zone.kind] ?? ZONE_STYLES.custom}
          {@const isNested = Boolean(zone.parent_id)}
          {@const isOverlay = !isNested && (zone.kind === 'custom' || zone.kind === 'outdoor')}
          {@const isHi = !ghost && highlightedZoneId === zone.id}
          {@const c = polygonCentroid(zone.polygon)}
          {@const area = polygonAreaM2(zone.polygon)}
          {@const minY = Math.min(...zone.polygon.map(p => p[1]))}
          {@const maxY = Math.max(...zone.polygon.map(p => p[1]))}
          {@const minX = Math.min(...zone.polygon.map(p => p[0]))}
          {@const labelY = isOverlay ? minY + 0.42 : isNested ? minY + 0.24 : (area >= 3 ? c[1] - 0.14 : c[1])}
          {@const labelX = isOverlay ? minX + 0.35 : c[0]}
          <g class="fp-zone-g">
            <polygon
              points={polygonPointsAttr(zone.polygon)}
              fill={zone.color || st.fill}
              fill-opacity={isOverlay ? 0.18 : isNested ? 0.52 : 0.92}
              stroke={isHi ? '#20635c' : st.stroke}
              stroke-width={isHi ? 0.11 : (isOverlay ? 0.065 : isNested ? 0.048 : 0.038)}
              stroke-dasharray={isNested || isOverlay || st.dash ? (st.dash ?? '0.14 0.09') : undefined}
            />
            {#if !ghost}
              {#if isOverlay}
                <text
                  x={labelX}
                  y={labelY}
                  text-anchor="start"
                  dominant-baseline="middle"
                  font-size="0.25"
                  font-weight="700"
                  letter-spacing="0.01"
                  fill={st.label}
                  paint-order="stroke"
                  stroke="#ffffff"
                  stroke-width="0.1"
                  stroke-linejoin="round"
                  pointer-events="none"
                >
                  {zone.name} · {area.toFixed(0)} m²
                </text>
              {:else}
                <text
                  x={c[0]}
                  y={maxY - minY < 1.2 && isNested ? minY - 0.18 : labelY}
                  text-anchor="middle"
                  dominant-baseline="middle"
                  font-size={isNested ? '0.22' : (area >= 8 ? '0.35' : '0.28')}
                  font-weight="600"
                  letter-spacing="-0.01"
                  fill={st.label}
                  paint-order="stroke"
                  stroke={zone.color || st.fill}
                  stroke-width="0.08"
                  stroke-linejoin="round"
                  pointer-events="none"
                >
                  {zone.name}
                </text>
                {#if area >= 3 && !isNested}
                  <text
                    x={c[0]}
                    y={c[1] + 0.24}
                    text-anchor="middle"
                    dominant-baseline="middle"
                    font-size="0.21"
                    fill={st.label}
                    opacity="0.74"
                    pointer-events="none"
                  >
                    {area.toFixed(1)} m²
                  </text>
                {/if}
              {/if}
            {/if}
          </g>
        {/each}
      {/if}

      {#each fixtures as fix (fix.id)}
        {@const cx = fix.x_m + fix.width_m / 2}
        {@const cy = fix.y_m + fix.height_m / 2}
        <g transform={fix.rotation_deg ? `rotate(${fix.rotation_deg} ${cx} ${cy})` : undefined}>
          {#if fix.kind === 'tree'}
            {@const r = Math.min(fix.width_m, fix.height_m) / 2}
            <circle cx={cx + 0.12} cy={cy + 0.14} r={r} fill="#263b2a" fill-opacity="0.08" />
            <circle cx={cx} cy={cy} r={r} fill="#c4dbb4" fill-opacity="0.76" stroke="#7ca269" stroke-width="0.05" />
            <circle cx={cx - r * 0.18} cy={cy - r * 0.16} r={r * 0.56} fill="#d7e8ca" fill-opacity="0.55" />
            <circle cx={cx} cy={cy} r={r * 0.14} fill="#6d5640" />
          {:else if fix.kind === 'stairs'}
            {@const treads = Math.max(4, Math.round(fix.height_m / 0.28))}
            <rect x={fix.x_m} y={fix.y_m} width={fix.width_m} height={fix.height_m} rx="0.05" fill="#f5f1e8" stroke="#7a8c94" stroke-width="0.05" />
            {#each Array.from({ length: treads - 1 }, (_, i) => i + 1) as step}
              {@const y = fix.y_m + (fix.height_m * step) / treads}
              <line x1={fix.x_m} y1={y} x2={fix.x_m + fix.width_m} y2={y} stroke="#9aa8ae" stroke-width="0.032" />
            {/each}
            <line x1={cx} y1={fix.y_m + fix.height_m * 0.8} x2={cx} y2={fix.y_m + fix.height_m * 0.2} stroke="#5a6e77" stroke-width="0.045" />
            <polyline points={`${cx - 0.16},${fix.y_m + fix.height_m * 0.34} ${cx},${fix.y_m + fix.height_m * 0.18} ${cx + 0.16},${fix.y_m + fix.height_m * 0.34}`} fill="none" stroke="#5a6e77" stroke-width="0.045" />
            {#if !ghost && fix.label}
              <rect x={cx - 0.52} y={cy - 0.18} width="1.04" height="0.36" rx="0.1" fill="#ffffff" fill-opacity="0.88" stroke="#c3d0d5" stroke-width="0.025" />
              <text x={cx} y={cy + 0.01} text-anchor="middle" dominant-baseline="middle" font-size="0.21" font-weight="700" fill="#324a54">{fix.label}</text>
            {/if}
          {:else}
            {@const isTech = fix.kind === 'rack' || fix.kind === 'panel'}
            <rect
              x={fix.x_m} y={fix.y_m} width={fix.width_m} height={fix.height_m} rx="0.07"
              fill={isTech ? '#d6e6ea' : '#e9e0d3'}
              stroke={isTech ? '#4c7b8a' : '#ad9d86'}
              stroke-width="0.045"
            />
            {#if isTech}
              <line x1={fix.x_m + 0.1} y1={fix.y_m + fix.height_m * 0.3} x2={fix.x_m + fix.width_m - 0.1} y2={fix.y_m + fix.height_m * 0.3} stroke="#7aa3b0" stroke-width="0.025" />
              <line x1={fix.x_m + 0.1} y1={fix.y_m + fix.height_m * 0.7} x2={fix.x_m + fix.width_m - 0.1} y2={fix.y_m + fix.height_m * 0.7} stroke="#7aa3b0" stroke-width="0.025" />
            {/if}
            {#if !ghost && fix.label}
              <text x={cx} y={cy} text-anchor="middle" dominant-baseline="middle" font-size="0.21" font-weight="600" fill={isTech ? '#234a57' : '#594b39'} pointer-events="none">{fix.label}</text>
            {/if}
          {/if}
        </g>
      {/each}

      {#each walls as wall (wall.id)}
        {@const geom = decomposeWall(wall)}
        {@const stroke = wallColor(wall.kind)}
        {@const len = distanceM(wall.a, wall.b)}
        <g>
          {#each geom.segments as seg}
            <line
              x1={seg.a[0]} y1={seg.a[1]} x2={seg.b[0]} y2={seg.b[1]}
              {stroke}
              stroke-width={wall.thickness_m}
              stroke-linecap="square"
              stroke-dasharray={wall.kind === 'fence' ? '0.26 0.15' : undefined}
            />
          {/each}
          {#each geom.openings as op (op.opening.id)}
            {#if op.opening.kind === 'window'}
              {@const half = op.thickness * 0.48}
              <line x1={op.p1[0]} y1={op.p1[1]} x2={op.p2[0]} y2={op.p2[1]} stroke="#ffffff" stroke-width={op.thickness * 0.92} />
              <line x1={op.p1[0]} y1={op.p1[1]} x2={op.p2[0]} y2={op.p2[1]} stroke="#5e96a8" stroke-width={Math.max(0.04, op.thickness * 0.25)} />
              <line x1={op.p1[0] - op.nx * half} y1={op.p1[1] - op.ny * half} x2={op.p1[0] + op.nx * half} y2={op.p1[1] + op.ny * half} stroke={stroke} stroke-width="0.04" />
              <line x1={op.p2[0] - op.nx * half} y1={op.p2[1] - op.ny * half} x2={op.p2[0] + op.nx * half} y2={op.p2[1] + op.ny * half} stroke={stroke} stroke-width="0.04" />
            {:else if op.opening.kind === 'door' && op.doorArcPath && op.doorLeafEnd}
              {@const hinge = op.opening.swing.endsWith('right') ? op.p2 : op.p1}
              <path d={op.doorArcPath} fill="none" stroke="#8aa0a8" stroke-width="0.032" stroke-dasharray="0.09 0.07" />
              <line x1={hinge[0]} y1={hinge[1]} x2={op.doorLeafEnd[0]} y2={op.doorLeafEnd[1]} stroke="#634f3d" stroke-width="0.068" stroke-linecap="round" />
            {:else}
              <line x1={op.p1[0]} y1={op.p1[1]} x2={op.p2[0]} y2={op.p2[1]} stroke="#a1b4ba" stroke-width="0.045" stroke-dasharray="0.12 0.1" />
            {/if}
          {/each}

          {#if showDims && !ghost && (wall.kind === 'exterior' || (scope !== 'overview' && len >= 2.6))}
            {@const mx = (wall.a[0] + wall.b[0]) / 2}
            {@const my = (wall.a[1] + wall.b[1]) / 2}
            {@const ux = (wall.b[0] - wall.a[0]) / len}
            {@const uy = (wall.b[1] - wall.a[1]) / len}
            {@const nx = -uy}
            {@const ny = ux}
            {@const outwardSign = (wall.kind === 'exterior' && boundsCenter)
              ? ((mx - boundsCenter[0]) * nx + (my - boundsCenter[1]) * ny >= 0 ? 1 : -1)
              : 1}
            {@const off = (wall.kind === 'exterior' ? 0.56 : 0.28) * outwardSign}
            {@const tx = mx + nx * off}
            {@const ty = my + ny * off}
            {@const isVert = Math.abs(uy) > Math.abs(ux)}
            <g pointer-events="none">
              <text
                x={tx}
                y={ty}
                text-anchor="middle"
                dominant-baseline="middle"
                transform={isVert ? `rotate(-90 ${tx.toFixed(3)} ${ty.toFixed(3)})` : undefined}
                font-size={wall.kind === 'exterior' ? '0.28' : '0.21'}
                font-weight={wall.kind === 'exterior' ? '600' : '500'}
                font-family="ui-monospace, monospace"
                fill={wall.kind === 'exterior' ? '#36505a' : '#657d87'}
                paint-order="stroke"
                stroke="#f9f9f5"
                stroke-width="0.11"
                stroke-linejoin="round"
              >
                {formatLengthM(len)}
              </text>
            </g>
          {/if}
        </g>
      {/each}
    </g>
  {/if}
{/snippet}

{#snippet renderTreeNodes(nodes: LocationTreeNode[], depth: number)}
  {#each nodes as node (node.dotted)}
    {@const totalCount = countTreeItems(node)}
    <div class="fp-tree-item" style={`padding-left:${depth * 14}px`}>
      <button
        type="button"
        class="fp-tree-row"
        class:active={highlightedZoneId === node.zoneId && Boolean(node.zoneId)}
        onclick={() => {
          if (node.zoneId && plan) {
            const z = plan.zones.find(item => item.id === node.zoneId);
            if (z) focusZone(z);
          } else if (node.itemIds.length) {
            const p = placementByRecord.get(node.itemIds[0]);
            if (p) focusPlacement(p);
          } else if (node.levelId && plan) {
            const lvl = levelById.get(node.levelId);
            if (lvl?.building_id) {
              scope = lvl.building_id;
              activeLevelId = lvl.id;
              activeOrdinal = lvl.ordinal;
            } else {
              scope = 'overview';
            }
          }
        }}
      >
        <span class="fp-tree-seg mono">{node.segment}</span>
        {#if totalCount > 0}
          <span class="fp-tree-count">{totalCount}</span>
        {/if}
      </button>
      {#if node.itemIds.length > 0}
        <div class="fp-tree-leaves" style={`padding-left:${(depth + 1) * 14}px`}>
          {#each node.itemIds as itemId (itemId)}
            {@const p = placementByRecord.get(itemId)}
            {@const rec = byId.get(itemId)}
            <button
              type="button"
              class="fp-tree-device"
              class:active={highlightedRecordId === itemId}
              onclick={() => { if (p) focusPlacement(p); }}
            >
              <span class="fp-dot-sm" style={`background:${pinColor(placedItems.find(i => i.id === itemId) ?? { id: itemId, label: '', kind: 'device', role: 'device', status: 'unknown', level_id: '', x_m: 0, y_m: 0, z_m: null, mount: null, location_path: '', location_segments: [] })}`}></span>
              <span>{rec?.name ?? itemId}</span>
              {#if p?.z_m !== null && p?.z_m !== undefined}<span class="muted">{p.z_m.toFixed(1)}m</span>{/if}
            </button>
          {/each}
        </div>
      {/if}
      {#if node.children.length > 0}
        {@render renderTreeNodes(node.children, depth + 1)}
      {/if}
    </div>
  {/each}
{/snippet}

{#if !plan}
  <section class="card fp-empty-card">
    <div class="fp-empty-inner">
      <div class="fp-empty-badge">siteplan.v1 · metric</div>
      <h2>No digital floor plan configured yet</h2>
      <p class="muted">
        Map your property lot, outdoor garden, multiple buildings, multi-story floors, overlapping zones, and exact
        metric room dimensions — using the same dotted location format (<span class="mono">House_ground.bedroom.table</span>)
        shared with <span class="mono">chains-automation</span>.
      </p>
      {#if viewer.role === 'admin'}
        <div class="fp-empty-actions">
          <button type="button" class="primary" onclick={() => initializePlan('sample')}>
            Load sample House + Garage + Garden
          </button>
          <button type="button" class="light" onclick={() => initializePlan('blank')}>
            Start blank property lot
          </button>
          <label class="light fp-file-btn">
            Import siteplan.v1.json
            <input type="file" accept="application/json,.json" onchange={handleImportJson} hidden />
          </label>
        </div>
      {:else}
        <p class="muted">Sign in as an administrator to create or import the property floor plan.</p>
      {/if}
    </div>
  </section>
{:else if editMode && viewer.role === 'admin'}
  <FloorPlanEditor
    initialPlan={plan}
    initialLevelId={currentLevel?.id ?? plan.levels[0]?.id ?? null}
    onSave={async updated => {
      await savePlanToServer(updated);
      editMode = false;
    }}
    onDeletePlan={() => { confirmDeletePlan = true; }}
    onCancel={() => { editMode = false; }}
  />
{:else}
  <section class="fp-shell card">
    <!-- Top Toolbar -->
    <header class="fp-toolbar">
      <div class="fp-toolbar-group">
        <div class="pill-group" role="tablist" aria-label="Property scope">
          <button
            type="button"
            class="pill"
            class:active={scope === 'overview'}
            onclick={() => { scope = 'overview'; activeCluster = null; }}
          >
            Property overview
          </button>
          {#each plan.buildings as bld (bld.id)}
            <button
              type="button"
              class="pill"
              class:active={scope === bld.id}
              onclick={() => { scope = bld.id; activeCluster = null; }}
            >
              {bld.name}
            </button>
          {/each}
        </div>

        {#if scope === 'overview' && storyOrdinals.length > 1}
          <div class="fp-divider"></div>
          <div class="pill-group" aria-label="Story level">
            {#each storyOrdinals as ord (ord)}
              <button
                type="button"
                class="pill"
                class:active={activeOrdinal === ord}
                onclick={() => { activeOrdinal = ord; activeCluster = null; }}
              >
                {storyLabel(ord)}
              </button>
            {/each}
          </div>
        {:else if scope !== 'overview' && scopedLevels.length > 0}
          <div class="fp-divider"></div>
          <div class="pill-group" aria-label="Building stories">
            {#each scopedLevels as lvl (lvl.id)}
              <button
                type="button"
                class="pill"
                class:active={currentLevel?.id === lvl.id}
                onclick={() => { activeLevelId = lvl.id; activeOrdinal = lvl.ordinal; activeCluster = null; }}
              >
                {lvl.name.replace(/^[^—-]+[-—]\s*/, '')}
                <span class="fp-elev">{lvl.elevation_m >= 0 ? `+${lvl.elevation_m}` : lvl.elevation_m}m</span>
              </button>
            {/each}
          </div>
        {/if}
      </div>

      <div class="fp-toolbar-group">
        <div class="fp-search-wrap">
          <input
            type="search"
            aria-label="Locate device or zone path"
            placeholder="Locate path or device…"
            bind:value={searchQuery}
          />
          {#if searchResults.length > 0}
            <div class="fp-search-drop">
              {#each searchResults as res (res.type + ':' + res.id)}
                <button
                  type="button"
                  onclick={() => {
                    searchQuery = '';
                    if (res.type === 'device') {
                      const p = placementByRecord.get(res.id);
                      if (p) focusPlacement(p);
                    } else {
                      const z = plan.zones.find(item => item.id === res.id);
                      if (z) focusZone(z);
                    }
                  }}
                >
                  <span class="tag">{res.type}</span>
                  <strong>{res.title}</strong>
                  <span class="mono muted">{res.subtitle}</span>
                </button>
              {/each}
            </div>
          {/if}
        </div>

        <label class="fp-toggle"><input type="checkbox" bind:checked={showDimensions} /> Dimensions</label>
        <label class="fp-toggle"><input type="checkbox" bind:checked={showZones} /> Zones</label>
        <label class="fp-toggle"><input type="checkbox" bind:checked={showCables} /> Cables</label>
        {#if belowLevel}
          <label class="fp-toggle"><input type="checkbox" bind:checked={showOnionSkin} /> Below floor</label>
        {/if}
      </div>

      <div class="fp-toolbar-group">
        {#if viewer.role === 'admin'}
          <button
            type="button"
            class={pickSpotMode ? 'primary fp-btn-sm' : 'light fp-btn-sm'}
            onclick={() => {
              pickSpotMode = !pickSpotMode;
              placingRecordId = null;
              activeCluster = null;
            }}
          >
            {pickSpotMode ? 'Cancel placing' : '+ Place device'}
          </button>
          <button type="button" class="light fp-btn-sm" onclick={() => { editMode = true; pickSpotMode = false; }}>
            Edit plan
          </button>
          <label class="light fp-btn-sm fp-file-btn">
            Import JSON
            <input type="file" accept="application/json,.json" onchange={handleImportJson} hidden />
          </label>
          <button type="button" class="danger fp-btn-sm" onclick={() => { confirmDeletePlan = true; }}>
            Delete plan
          </button>
        {/if}
        <button type="button" class="light fp-btn-sm" onclick={exportJson}>Export JSON</button>
        <button type="button" class="light fp-btn-sm" onclick={exportSvg}>Export SVG</button>
      </div>
    </header>

    {#if pickSpotMode}
      <div class="fp-place-banner">
        <strong>Click anywhere on the floor plan</strong> to place
        {placingRecordId ? (byId.get(placingRecordId)?.name ?? placingRecordId) : 'a device'}
        {#if hoverPlaceHint}
          — <span class="mono">{hoverPlaceHint}</span>
        {/if}
      </div>
    {/if}

    <div class="fp-main-split">
      <!-- Interactive Architectural Canvas -->
      <div class="fp-canvas-stage" bind:this={containerEl}>
        <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
        <svg
          bind:this={svgEl}
          class="fp-svg"
          class:cursor-cross={pickSpotMode}
          viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
          onwheel={handleWheel}
          onpointerdown={handlePointerDown}
          onpointermove={handlePointerMove}
          onpointerup={handlePointerUp}
          role="img"
          aria-label={`${plan.name} architectural floor plan`}
        >
          <defs>
            <pattern id="fp-view-grid-sm" width="1" height="1" patternUnits="userSpaceOnUse">
              <path d="M 1 0 L 0 0 0 1" fill="none" stroke="#e9efee" stroke-width="0.022" />
            </pattern>
            <pattern id="fp-view-grid-lg" width="5" height="5" patternUnits="userSpaceOnUse">
              <rect width="5" height="5" fill="url(#fp-view-grid-sm)" />
              <path d="M 5 0 L 0 0 0 5" fill="none" stroke="#d9e3e5" stroke-width="0.036" />
            </pattern>
            <pattern id="fp-roof-hatch" width="0.7" height="0.7" patternUnits="userSpaceOnUse" patternTransform="rotate(35)">
              <rect width="0.7" height="0.7" fill="#e9eff0" />
              <line x1="0" y1="0" x2="0" y2="0.7" stroke="#cfdadd" stroke-width="0.09" />
            </pattern>
            <filter id="fp-building-shadow" x="-10%" y="-10%" width="125%" height="125%">
              <feDropShadow dx="0.22" dy="0.28" stdDeviation="0.26" flood-color="#19333d" flood-opacity="0.16" />
            </filter>
            <filter id="fp-pin-shadow" x="-30%" y="-30%" width="160%" height="160%">
              <feDropShadow dx="0" dy="0.06" stdDeviation="0.07" flood-color="#14282f" flood-opacity="0.26" />
            </filter>
          </defs>

          <!-- Architectural paper backdrop -->
          <rect x={view.x - 40} y={view.y - 40} width={view.w + 80} height={view.h + 80} fill="#f9f9f5" />
          <rect x={-10} y={-10} width={plan.site.width_m + 30} height={plan.site.height_m + 30} fill="url(#fp-view-grid-lg)" />

          {#if scope === 'overview'}
            <!-- Lot perimeter -->
            <rect
              x="0" y="0" width={plan.site.width_m} height={plan.site.height_m}
              fill="#f1f5ec" stroke="#9db296" stroke-width="0.09" stroke-dasharray="0.4 0.22"
            />
            {#if showDimensions}
              <text x={plan.site.width_m / 2} y="-0.65" text-anchor="middle" font-size="0.44" font-weight="600" font-family="ui-monospace, monospace" fill="#546c5c">
                {formatLengthM(plan.site.width_m)}
              </text>
              <text x="-0.75" y={plan.site.height_m / 2} text-anchor="middle" font-size="0.44" font-weight="600" font-family="ui-monospace, monospace" fill="#546c5c" transform={`rotate(-90 -0.75 ${plan.site.height_m / 2})`}>
                {formatLengthM(plan.site.height_m)}
              </text>
            {/if}

            <!-- Outdoor garden zones, fences, trees -->
            {#if outdoorLevel}
              {@render renderLevelGeometry(outdoorLevel, false, false, null)}
            {/if}

            <!-- All buildings rendered in-place with drop shadow -->
            {#each plan.buildings as bld (bld.id)}
              {@const bLvl = buildingActiveLevel(bld)}
              {@const bounds = buildingBounds(bld)}
              {@const bCenter: Point2D = [bounds.minX + bounds.width / 2, bounds.minY + bounds.height / 2]}
              {@const pillLabel = bLvl ? `${bld.name} · ${storyLabel(bLvl.ordinal)}` : `${bld.name} · ${buildingMissingFloorSummary(bld)}`}
              {@const pillW = Math.max(3.6, pillLabel.length * 0.22 + 0.85)}
              <g transform={`translate(${bld.origin_m[0]}, ${bld.origin_m[1]}) rotate(${bld.rotation_deg})`}>
                {#if bLvl}
                  {@const lvlFp = effectiveLevelFootprint(bLvl, bld) ?? bld.footprint}
                  {@const lvlCenter = polygonCentroid(lvlFp)}
                  {#if bLvl.footprint && bLvl.footprint.length >= 3}
                    <!-- Lower-roof / full-building footprint shown as muted hatch under smaller story -->
                    <polygon
                      points={polygonPointsAttr(bld.footprint)}
                      fill="url(#fp-roof-hatch)"
                      fill-opacity="0.72"
                      stroke="#98abb3"
                      stroke-width="0.06"
                      stroke-dasharray="0.24 0.14"
                    />
                  {/if}
                  <polygon
                    points={polygonPointsAttr(lvlFp)}
                    fill="#ffffff"
                    stroke="#9eb2ba"
                    stroke-width="0.06"
                    filter="url(#fp-building-shadow)"
                  />
                  {@render renderLevelGeometry(bLvl, false, showDimensions, lvlCenter)}
                {:else}
                  <!-- Architectural roof silhouette clipped to exact polygon footprint -->
                  {@const roofCenter = polygonCentroid(bld.footprint)}
                  <g
                    class="fp-roof-silhouette"
                    role="button"
                    tabindex="0"
                    aria-label={`Open ${bld.name}`}
                    onclick={() => { scope = bld.id; activeCluster = null; }}
                    onkeydown={e => { if (e.key === 'Enter' || e.key === ' ') { scope = bld.id; activeCluster = null; } }}
                  >
                    <polygon
                      points={polygonPointsAttr(bld.footprint)}
                      fill="url(#fp-roof-hatch)"
                      fill-opacity="0.82"
                      stroke="#92a6ae"
                      stroke-width="0.08"
                      stroke-dasharray="0.28 0.16"
                    />
                    <text
                      x={roofCenter[0]}
                      y={roofCenter[1] - 0.22}
                      text-anchor="middle"
                      dominant-baseline="middle"
                      font-size="0.42"
                      font-weight="650"
                      fill="#455d66"
                      paint-order="stroke"
                      stroke="#eef3f4"
                      stroke-width="0.16"
                    >
                      {bld.name}
                    </text>
                    <text
                      x={roofCenter[0]}
                      y={roofCenter[1] + 0.34}
                      text-anchor="middle"
                      dominant-baseline="middle"
                      font-size="0.28"
                      fill="#5f7680"
                      paint-order="stroke"
                      stroke="#eef3f4"
                      stroke-width="0.14"
                    >
                      No {storyLabel(activeOrdinal)} ({buildingMissingFloorSummary(bld)})
                    </text>
                  </g>
                {/if}
                <!-- Building header pill positioned cleanly above north edge -->
                <g
                  class="fp-bld-pill"
                  role="button"
                  tabindex="0"
                  aria-label={`Open ${bld.name}`}
                  onclick={() => { scope = bld.id; activeCluster = null; }}
                  onkeydown={e => { if (e.key === 'Enter' || e.key === ' ') { scope = bld.id; activeCluster = null; } }}
                >
                  <rect
                    x={bounds.minX}
                    y={bounds.minY - 1.32}
                    width={pillW}
                    height="0.64"
                    rx="0.24"
                    fill={bLvl ? '#14282f' : '#5a7079'}
                    fill-opacity="0.92"
                  />
                  <text
                    x={bounds.minX + 0.38}
                    y={bounds.minY - 0.99}
                    dominant-baseline="middle"
                    font-size="0.34"
                    font-weight="700"
                    fill="#e6faf6"
                  >
                    {pillLabel}
                  </text>
                </g>
              </g>
            {/each}
          {:else if currentLevel}
            <!-- Single-building floor view -->
            {@const curBld = currentLevel.building_id ? buildingById.get(currentLevel.building_id) : undefined}
            {@const curFp = curBld ? (effectiveLevelFootprint(currentLevel, curBld) ?? curBld.footprint) : null}
            {@const curCenter: Point2D | null = curFp ? polygonCentroid(curFp) : null}
            {#if curBld && curFp}
              {#if currentLevel.footprint && currentLevel.footprint.length >= 3}
                <!-- Lower-roof / full-building outline beneath a custom-sized story -->
                <polygon
                  points={polygonPointsAttr(curBld.footprint)}
                  fill="url(#fp-roof-hatch)"
                  fill-opacity="0.72"
                  stroke="#98abb3"
                  stroke-width="0.06"
                  stroke-dasharray="0.24 0.14"
                />
              {/if}
              <polygon
                points={polygonPointsAttr(curFp)}
                fill="#ffffff"
                stroke="#b9c8ce"
                stroke-width="0.06"
                filter="url(#fp-building-shadow)"
              />
            {/if}
            {#if showOnionSkin && belowLevel}
              {@render renderLevelGeometry(belowLevel, true, false, curCenter)}
            {/if}
            {@render renderLevelGeometry(currentLevel, false, showDimensions, curCenter)}
          {/if}

          <!-- Documented cable paths overlay -->
          {#each cableOverlay as edge (edge.id)}
            {@const mx = (edge.a[0] + edge.b[0]) / 2}
            {@const my = (edge.a[1] + edge.b[1]) / 2}
            {@const dx = edge.b[0] - edge.a[0]}
            {@const dy = edge.b[1] - edge.a[1]}
            {@const len = Math.max(0.01, Math.hypot(dx, dy))}
            {@const bend = Math.min(1.4, len * 0.16)}
            {@const cx = mx - (dy / len) * bend}
            {@const cy = my + (dx / len) * bend}
            <path
              d={`M ${edge.a[0].toFixed(3)} ${edge.a[1].toFixed(3)} Q ${cx.toFixed(3)} ${cy.toFixed(3)} ${edge.b[0].toFixed(3)} ${edge.b[1].toFixed(3)}`}
              fill="none"
              stroke={edge.crossLevel ? '#b7734c' : '#1f7a8c'}
              stroke-width={scope === 'overview' ? 0.08 : 0.055}
              stroke-opacity="0.72"
              stroke-dasharray={edge.crossLevel ? '0.22 0.14' : undefined}
              pointer-events="none"
            />
          {/each}

          <!-- Placed device pins & co-located stack badges -->
          {#each visibleClusters as entry (entry.cluster.id)}
            {@const cluster = entry.cluster}
            {@const [px, py] = entry.displayPos}
            {@const isStack = cluster.items.length > 1}
            {@const primary = cluster.items[0]}
            {@const color = pinColor(primary)}
            {@const isHi = cluster.items.some(i => i.id === highlightedRecordId)}
            {@const r = scope === 'overview' ? 0.38 : 0.28}
            <g
              class="fp-pin"
              onclick={e => openCluster(cluster, e)}
              role="button"
              tabindex="0"
              aria-label={isStack ? `${cluster.items.length} co-located devices` : primary.label}
              onkeydown={e => { if (e.key === 'Enter') openCluster(cluster, e as unknown as MouseEvent); }}
            >
              {#if isHi}
                <circle cx={px} cy={py} r={r * 2.1} fill="none" stroke="#20635c" stroke-width={r * 0.28} class="fp-pulse" />
              {/if}
              {#if isStack}
                <!-- Layered stack ring -->
                <circle cx={px + r * 0.22} cy={py + r * 0.22} r={r} fill="#18343d" fill-opacity="0.28" />
                <circle cx={px} cy={py} r={r * 1.15} fill="#14282f" stroke="#ffffff" stroke-width={r * 0.25} filter="url(#fp-pin-shadow)" />
                <text x={px} y={py + 0.02} text-anchor="middle" dominant-baseline="middle" font-size={r * 1.05} font-weight="800" fill="#ffffff">
                  {cluster.items.length}
                </text>
              {:else}
                <circle cx={px} cy={py} r={r} fill={color} stroke="#ffffff" stroke-width={r * 0.26} filter="url(#fp-pin-shadow)" />
                <text x={px} y={py + 0.02} text-anchor="middle" dominant-baseline="middle" font-size={r * 0.92} font-weight="700" fill="#ffffff">
                  {pinGlyph(primary)}
                </text>
              {/if}

              <!-- Crisp pill label under pin -->
              {#if view.w <= 36}
                {@const pillText = isStack ? `${cluster.items.length} stacked` : primary.label.slice(0, 18)}
                {@const pillW = Math.max(1.2, pillText.length * (r * 0.44) + r * 0.9)}
                {@const pillH = r * 1.15}
                <rect
                  x={px - pillW / 2}
                  y={py + r * 1.25}
                  width={pillW}
                  height={pillH}
                  rx={pillH / 2}
                  fill="#ffffff"
                  fill-opacity="0.93"
                  stroke={isHi ? '#20635c' : '#c6d6da'}
                  stroke-width={r * 0.12}
                />
                <text
                  x={px}
                  y={py + r * 1.25 + pillH / 2 + 0.01}
                  text-anchor="middle"
                  dominant-baseline="middle"
                  font-size={r * 0.68}
                  font-weight="600"
                  fill="#1d353e"
                >
                  {pillText}
                </text>
              {/if}
            </g>
          {/each}

          <!-- Placement mode ghost cursor -->
          {#if pickSpotMode && cursorM}
            <circle cx={cursorM[0]} cy={cursorM[1]} r={scope === 'overview' ? 0.36 : 0.26} fill="#20635c" fill-opacity="0.35" stroke="#20635c" stroke-width="0.08" stroke-dasharray="0.12 0.08" pointer-events="none" />
          {/if}
        </svg>

        <!-- HUD: Architectural North Compass Rose (top-right) -->
        <div class="fp-compass" title={`North: ${plan.site.north_deg}°`}>
          <svg viewBox="-20 -20 40 40" width="44" height="44" aria-hidden="true">
            <circle cx="0" cy="0" r="18" fill="#ffffff" fill-opacity="0.9" stroke="#cfdce0" stroke-width="1.2" />
            <g transform={`rotate(${plan.site.north_deg})`}>
              <polygon points="0,-13 4,0 0,-3 -4,0" fill="#20635c" />
              <polygon points="0,13 4,0 0,3 -4,0" fill="#b7c8ce" />
              <text x="0" y="-13.5" text-anchor="middle" font-size="6.5" font-weight="800" fill="#17383d">N</text>
            </g>
          </svg>
        </div>

        <!-- HUD: Scale bar & live metric coords (bottom-left) -->
        <div class="fp-canvas-hud-bl">
          <div class="fp-scalebar" title={`Scale bar: ${scaleBar.meters} meters`}>
            <div class="fp-scalebar-line" style={`width:${Math.round(scaleBar.pct * 4.5)}px`}></div>
            <span class="mono">{scaleBar.meters} m</span>
          </div>
          {#if cursorM}
            <span class="mono muted">{cursorM[0].toFixed(2)} m, {cursorM[1].toFixed(2)} m</span>
          {/if}
        </div>

        <!-- HUD: Zoom controls (bottom-right) -->
        <div class="fp-zoom-controls">
          <button type="button" onclick={() => zoomBy(0.8)} aria-label="Zoom in">+</button>
          <button type="button" onclick={() => zoomBy(1.25)} aria-label="Zoom out">−</button>
          <button type="button" onclick={fitToView} aria-label="Fit to view">Fit</button>
        </div>

        <!-- Floating Popover for clicked Device Pin or Co-located Stack -->
        {#if activeCluster}
          {@const c = activeCluster.cluster}
          <div
            class="fp-stack-popover"
            style={`left:${activeCluster.screenX}px; top:${activeCluster.screenY}px`}
            role="dialog"
            aria-label="Placed devices at this spot"
          >
            <header>
              <div>
                <strong>{c.items.length > 1 ? `${c.items.length} co-located devices` : c.items[0].label}</strong>
                <span class="muted mono">{levelById.get(c.level_id)?.name ?? c.level_id} · ({c.x_m.toFixed(1)}m, {c.y_m.toFixed(1)}m)</span>
              </div>
              <button type="button" class="close" aria-label="Close popover" onclick={() => activeCluster = null}>×</button>
            </header>
            <ul class="fp-stack-list">
              {#each c.items as item (item.id)}
                <li>
                  <div class="fp-stack-item-top">
                    <span class="fp-dot-sm" style={`background:${pinColor(item)}`}></span>
                    <button type="button" class="text-button" onclick={() => { onOpenRecord(item.id); activeCluster = null; }}>
                      <strong>{item.label}</strong>
                    </button>
                    <span class="tag">{item.role}</span>
                    {#if item.z_m !== null && item.z_m !== undefined}
                      <span class="tag">{item.z_m.toFixed(1)} m</span>
                    {/if}
                    {#if item.mount}
                      <span class="tag">{item.mount}</span>
                    {/if}
                  </div>
                  <div class="fp-stack-item-sub">
                    <span class="mono muted">{item.location_path}</span>
                    {#if viewer.role === 'admin'}
                      <button
                        type="button"
                        class="text-button"
                        onclick={() => {
                          const existing = placementByRecord.get(item.id) ?? null;
                          placementModal = {
                            levelId: item.level_id,
                            xM: item.x_m,
                            yM: item.y_m,
                            recordId: item.id,
                            existing,
                          };
                          activeCluster = null;
                        }}
                      >
                        Edit
                      </button>
                    {/if}
                  </div>
                </li>
              {/each}
            </ul>
            {#if viewer.role === 'admin'}
              <footer>
                <button
                  type="button"
                  class="light fp-btn-sm"
                  onclick={() => {
                    placementModal = {
                      levelId: c.level_id,
                      xM: c.x_m,
                      yM: c.y_m,
                      recordId: null,
                      existing: null,
                    };
                    activeCluster = null;
                  }}
                >
                  + Place another device here
                </button>
              </footer>
            {/if}
          </div>
        {/if}
      </div>

      <!-- Right Collapsible Sidebar: Location Tree + Devices -->
      <aside class="fp-sidebar">
        <div class="fp-side-tabs">
          <button type="button" class:active={sidebarTab === 'tree'} onclick={() => sidebarTab = 'tree'}>
            Location tree
          </button>
          <button type="button" class:active={sidebarTab === 'devices'} onclick={() => sidebarTab = 'devices'}>
            Devices <span class="tab-count">{placedItems.length}/{placeableDevices.length}</span>
          </button>
        </div>

        {#if sidebarTab === 'tree'}
          <div class="fp-side-scroll">
            {#if locationTree.length > 0}
              {@render renderTreeNodes(locationTree, 0)}
            {:else}
              <p class="muted fp-hint">No zones or placements yet.</p>
            {/if}
          </div>
        {:else}
          <div class="fp-side-scroll">
            <h5 class="fp-side-heading">Placed ({placedItems.length})</h5>
            {#each placedItems as item (item.id)}
              <div class="fp-device-row">
                <button type="button" class="fp-device-main" onclick={() => {
                  const p = placementByRecord.get(item.id);
                  if (p) focusPlacement(p);
                }}>
                  <span class="fp-dot-sm" style={`background:${pinColor(item)}`}></span>
                  <div>
                    <strong>{item.label}</strong>
                    <span class="mono muted fp-device-path">{item.location_path}</span>
                  </div>
                </button>
                <button type="button" class="text-button" onclick={() => onOpenRecord(item.id)}>Info</button>
              </div>
            {:else}
              <p class="muted fp-hint">No devices placed on the floor plan yet.</p>
            {/each}

            <h5 class="fp-side-heading">Unplaced ({unplacedDevices.length})</h5>
            {#each unplacedDevices.slice(0, 60) as dev (dev.id)}
              <div class="fp-device-row">
                <button type="button" class="fp-device-main" onclick={() => onOpenRecord(dev.id)}>
                  <span class="fp-dot-sm" style="background:#9eb2ba"></span>
                  <div>
                    <strong>{dev.name}</strong>
                    <span class="muted fp-device-path">{title(dev.kind)}{dev.data.role ? ` · ${dev.data.role}` : ''}</span>
                  </div>
                </button>
                {#if viewer.role === 'admin'}
                  <button
                    type="button"
                    class="light fp-btn-xs"
                    onclick={() => {
                      placingRecordId = dev.id;
                      pickSpotMode = true;
                      activeCluster = null;
                    }}
                  >
                    Place
                  </button>
                {/if}
              </div>
            {:else}
              <p class="muted fp-hint">All active devices have been placed!</p>
            {/each}
          </div>
        {/if}
      </aside>
    </div>
  </section>

  {#if placementModal}
    <PlacementModal
      {plan}
      entries={all}
      {placedItems}
      levelId={placementModal.levelId}
      xM={placementModal.xM}
      yM={placementModal.yM}
      initialRecordId={placementModal.recordId}
      existingPlacement={placementModal.existing}
      onSave={handleSavePlacement}
      onDelete={handleDeletePlacement}
      onClose={() => { placementModal = null; }}
    />
  {/if}
{/if}

{#if confirmDeletePlan && plan}
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
  <div class="fp-modal-backdrop" role="dialog" aria-modal="true" aria-label="Delete floor plan" tabindex="-1" onclick={e => { if (e.target === e.currentTarget && !deletingPlan) confirmDeletePlan = false; }} onkeydown={e => { if (e.key === 'Escape' && !deletingPlan) confirmDeletePlan = false; }}>
    <div class="fp-modal">
      <header class="fp-modal-head">
        <div>
          <span class="muted">Permanent action</span>
          <h3>Delete floor plan "{plan.name}"?</h3>
        </div>
        <button type="button" class="close" aria-label="Cancel delete" onclick={() => { confirmDeletePlan = false; }} disabled={deletingPlan}>×</button>
      </header>
      <div class="fp-modal-body">
        <p>
          This will permanently delete the floor plan geometry (all buildings, stories, walls, zones, and fixtures)
          {#if placements.length > 0}
            and clear <strong>{placements.length}</strong> placed {placements.length === 1 ? 'device' : 'devices'} from the floor plan.
          {:else}
            so you can start fresh or import another <span class="mono">siteplan.v1.json</span>.
          {/if}
        </p>
        <p class="muted fp-hint">Tip: you can click <strong>Export JSON</strong> first if you want a backup copy.</p>
        <footer class="fp-modal-foot">
          <span></span>
          <div class="fp-modal-actions">
            <button type="button" class="light" onclick={() => { confirmDeletePlan = false; }} disabled={deletingPlan}>Cancel</button>
            <button type="button" class="danger" onclick={handleDeletePlan} disabled={deletingPlan}>
              {deletingPlan ? 'Deleting…' : 'Delete floor plan'}
            </button>
          </div>
        </footer>
      </div>
    </div>
  </div>
{/if}
