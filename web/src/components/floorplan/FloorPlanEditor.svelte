<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import type {
    Building, Fixture, FixtureKind, Level, Opening, Point2D, SitePlan, Wall, Zone, ZoneKind,
  } from '../../siteplan/schema.ts';
  import {
    effectiveLevelFootprint, FLOOR_OPTIONS, floorLabel, floorSlugSuffix, resolveZonePaths, slugifySegment, validateSitePlan,
  } from '../../siteplan/schema.ts';
  import {
    buildingBounds, distanceM, formatLengthM, localToSite, polygonAreaM2, polygonCentroid,
    projectPointOnWall, resizeWallToLength, roundM, siteToLocal, snapPoint,
  } from '../../siteplan/geometry.ts';
  import {
    decomposeWall, polygonPointsAttr, wallColor, ZONE_STYLES,
  } from '../../siteplan/svg.ts';

  type Tool = 'select' | 'wall' | 'door' | 'window' | 'passage' | 'zone_rect' | 'zone_poly' | 'fixture' | 'calibrate';
  type Selection =
    | { type: 'wall'; id: string }
    | { type: 'zone'; id: string }
    | { type: 'fixture'; id: string }
    | { type: 'building'; id: string }
    | { type: 'level_footprint'; id: string }
    | null;

  const ZONE_KINDS: ZoneKind[] = [
    'living', 'bedroom', 'kitchen', 'bath', 'utility', 'office', 'garage', 'hallway', 'storage',
    'furniture', 'rack', 'lawn', 'garden', 'patio', 'driveway', 'deck', 'outdoor', 'custom',
  ];
  const FIXTURE_KINDS: FixtureKind[] = [
    'stairs', 'rack', 'panel', 'table', 'desk', 'shelf', 'cabinet', 'bed', 'counter', 'tree',
  ];
  const SWINGS: Opening['swing'][] = ['in-left', 'in-right', 'out-left', 'out-right', 'sliding', 'none'];

  let {
    initialPlan,
    initialLevelId = null,
    onSave,
    onDeletePlan,
    onCancel,
  }: {
    initialPlan: SitePlan;
    initialLevelId?: string | null;
    onSave: (plan: SitePlan) => Promise<void>;
    onDeletePlan?: () => void;
    onCancel: () => void;
  } = $props();

  let draft = $state<SitePlan>(untrack(() => structuredClone($state.snapshot(initialPlan))));
  let activeLevelId = $state<string>(untrack(() => (
    initialLevelId && initialPlan.levels.some(l => l.id === initialLevelId)
      ? initialLevelId
      : (initialPlan.levels[0]?.id ?? 'lvl:site')
  )));

  let tool = $state<Tool>('select');
  let fixtureKind = $state<FixtureKind>('rack');
  let wallKind = $state<Wall['kind']>('interior');
  let gridM = $state<number>(0.25);
  let ortho = $state<boolean>(true);
  let selection = $state<Selection>(null);

  // Undo / Redo stacks
  let undoStack = $state<SitePlan[]>([]);
  let redoStack = $state<SitePlan[]>([]);
  let dirty = $state(false);
  let saving = $state(false);
  let saveError = $state('');

  // Drawing transient state
  let wallStart = $state<Point2D | null>(null);
  let rectStart = $state<Point2D | null>(null);
  let polyPoints = $state<Point2D[]>([]);
  let cursorM = $state<Point2D | null>(null);
  let hoveredWallId = $state<string | null>(null);
  let hoveredOpeningPos = $state<{ wallId: string; offsetM: number; pt: Point2D } | null>(null);

  // Active drag state (tracks whether undo has been pushed on first real move)
  let dragState = $state<
    | { kind: 'pan'; startClient: Point2D; startView: { x: number; y: number } }
    | { kind: 'fixture'; id: string; offsetX: number; offsetY: number; moved: boolean }
    | { kind: 'wall_end'; id: string; end: 'a' | 'b'; moved: boolean }
    | { kind: 'wall_body'; id: string; startWorld: Point2D; origA: Point2D; origB: Point2D; moved: boolean }
    | { kind: 'zone_vertex'; id: string; index: number; moved: boolean }
    | { kind: 'zone_body'; id: string; startWorld: Point2D; origPoly: Point2D[]; moved: boolean }
    | { kind: 'building_body'; id: string; offsetX: number; offsetY: number; moved: boolean }
    | { kind: 'building_vertex'; id: string; index: number; inLocalFrame: boolean; moved: boolean }
    | { kind: 'level_vertex'; id: string; index: number; moved: boolean }
    | null
  >(null);

  // Blueprint trace image (client-side only)
  let blueprintUrl = $state<string | null>(null);
  let blueprintOpacity = $state(0.35);
  let blueprintScale = $state(1);
  let blueprintOffset = $state<Point2D>([0, 0]);
  let blueprintNatSize = $state<{ w: number; h: number }>({ w: 1000, h: 700 });
  let calPoints = $state<Point2D[]>([]);
  let calKnownMeters = $state('5.0');

  // Add building / Add story quick panels
  let showAddBuilding = $state(false);
  let newBuildingName = $state('Annex');
  let newBuildingW = $state(6);
  let newBuildingH = $state(5);

  let showAddLevel = $state(false);
  let newLevelBuildingId = $state<string>('');
  let newLevelOrdinal = $state(1);
  let newLevelName = $state('2nd Floor');
  let newLevelElevation = $state(2.7);
  let newLevelPrefix = $state('House_2nd');

  // Viewport (in meters)
  let svgEl: SVGSVGElement | undefined = $state();
  let view = $state({ x: -2, y: -2, w: 18, h: 13 });

  const activeLevel = $derived(draft.levels.find(l => l.id === activeLevelId) ?? draft.levels[0]);
  const activeBuilding = $derived(
    activeLevel?.building_id ? draft.buildings.find(b => b.id === activeLevel.building_id) ?? null : null,
  );
  const levelWalls = $derived(draft.walls.filter(w => w.level_id === activeLevelId));
  const levelZones = $derived(draft.zones.filter(z => z.level_id === activeLevelId));
  const levelFixtures = $derived(draft.fixtures.filter(f => f.level_id === activeLevelId));
  const resolvedPaths = $derived(resolveZonePaths(draft));
  const validationErrors = $derived(validateSitePlan(draft));

  const wallEndpoints = $derived.by(() => {
    const pts: Point2D[] = [];
    for (const w of levelWalls) {
      pts.push(w.a, w.b);
    }
    return pts;
  });

  const selectedWall = $derived(
    selection?.type === 'wall' ? draft.walls.find(w => w.id === selection!.id) ?? null : null,
  );
  const selectedZone = $derived(
    selection?.type === 'zone' ? draft.zones.find(z => z.id === selection!.id) ?? null : null,
  );
  const selectedFixture = $derived(
    selection?.type === 'fixture' ? draft.fixtures.find(f => f.id === selection!.id) ?? null : null,
  );
  const selectedBuilding = $derived(
    selection?.type === 'building' ? draft.buildings.find(b => b.id === selection!.id) ?? null : null,
  );
  const selectedLevelFootprint = $derived(
    selection?.type === 'level_footprint' ? draft.levels.find(l => l.id === selection!.id) ?? null : null,
  );

  // Check if newLevelBuildingId + newLevelOrdinal already exists
  const duplicateStoryWarning = $derived.by(() => {
    if (!showAddLevel || !newLevelBuildingId) return '';
    const existing = draft.levels.find(
      l => l.building_id === newLevelBuildingId && l.ordinal === Number(newLevelOrdinal),
    );
    return existing ? `This building already has a ${floorLabel(Number(newLevelOrdinal))} ("${existing.name}").` : '';
  });

  // Live X/Y metric ruler ticks pinned to the top and left edges of the viewport
  const rulerGuide = $derived.by(() => {
    const step = view.w <= 8 ? 0.5 : view.w <= 22 ? 1 : view.w <= 48 ? 2 : 5;
    const bar = Math.max(0.28, view.w * 0.024);
    const font = bar * 0.44;
    const startX = Math.floor(view.x / step) * step;
    const endX = Math.ceil((view.x + view.w) / step) * step;
    const xTicks: number[] = [];
    for (let x = startX; x <= endX + 1e-6; x += step) {
      xTicks.push(Number(x.toFixed(2)));
    }
    const startY = Math.floor(view.y / step) * step;
    const endY = Math.ceil((view.y + view.h) / step) * step;
    const yTicks: number[] = [];
    for (let y = startY; y <= endY + 1e-6; y += step) {
      yTicks.push(Number(y.toFixed(2)));
    }
    return { step, bar, font, xTicks, yTicks };
  });

  function uid(prefix: string): string {
    return `${prefix}_${Math.random().toString(36).slice(2, 8)}`;
  }

  function pushUndo() {
    undoStack = [...undoStack.slice(-39), structuredClone($state.snapshot(draft))];
    redoStack = [];
    dirty = true;
  }

  function undo() {
    const prev = undoStack.at(-1);
    if (!prev) return;
    redoStack = [...redoStack, structuredClone($state.snapshot(draft))];
    undoStack = undoStack.slice(0, -1);
    draft = prev;
    if (!draft.levels.some(l => l.id === activeLevelId)) {
      activeLevelId = draft.levels[0]?.id ?? activeLevelId;
    }
    selection = null;
    dirty = true;
  }

  function redo() {
    const next = redoStack.at(-1);
    if (!next) return;
    undoStack = [...undoStack, structuredClone($state.snapshot(draft))];
    redoStack = redoStack.slice(0, -1);
    draft = next;
    if (!draft.levels.some(l => l.id === activeLevelId)) {
      activeLevelId = draft.levels[0]?.id ?? activeLevelId;
    }
    selection = null;
    dirty = true;
  }

  function fitLevel() {
    if (activeBuilding) {
      const b = buildingBounds(activeBuilding);
      view = { x: b.minX - 1.5, y: b.minY - 1.5, w: Math.max(8, b.width + 3), h: Math.max(6, b.height + 3) };
    } else {
      view = { x: -1.5, y: -1.5, w: draft.site.width_m + 3, h: draft.site.height_m + 3 };
    }
  }

  $effect(() => {
    void activeLevelId;
    wallStart = null;
    rectStart = null;
    polyPoints = [];
    selection = null;
    fitLevel();
  });

  // Suggest smart defaults for + Story whenever building or floor ordinal changes
  function suggestStoryDefaults(buildingId: string, preferredOrdinal?: number) {
    const bld = buildingId ? draft.buildings.find(b => b.id === buildingId) : null;
    const existingOrdinals = new Set(
      draft.levels.filter(l => (l.building_id ?? '') === buildingId).map(l => l.ordinal),
    );
    let ord = preferredOrdinal;
    if (ord === undefined) {
      // Pick next unused floor starting from 0 (1st floor) upwards
      ord = 0;
      while (existingOrdinals.has(ord) && ord < 10) ord += 1;
    }
    newLevelOrdinal = ord;
    const lbl = floorLabel(ord);
    const titleLbl = lbl.replace(/^./, c => c.toUpperCase());
    newLevelName = bld ? `${bld.name} — ${titleLbl}` : titleLbl;
    newLevelElevation = roundM(ord * 2.7, 0.1);
    const bSlug = bld ? slugifySegment(bld.name) : 'Outdoor';
    newLevelPrefix = `${bSlug}_${floorSlugSuffix(ord)}`;
  }

  function openAddLevel() {
    showAddBuilding = false;
    showAddLevel = !showAddLevel;
    if (showAddLevel) {
      const bId = activeBuilding?.id ?? draft.buildings[0]?.id ?? '';
      newLevelBuildingId = bId;
      suggestStoryDefaults(bId);
    }
  }

  function clientToWorld(clientX: number, clientY: number): Point2D {
    if (!svgEl) return [0, 0];
    const rect = svgEl.getBoundingClientRect();
    const scaleX = view.w / rect.width;
    const scaleY = view.h / rect.height;
    const scale = Math.max(scaleX, scaleY);
    const renderedW = view.w / scale;
    const renderedH = view.h / scale;
    const padX = (rect.width - renderedW) / 2;
    const padY = (rect.height - renderedH) / 2;
    return [
      view.x + (clientX - rect.left - padX) * scale,
      view.y + (clientY - rect.top - padY) * scale,
    ];
  }

  function snappedWorld(raw: Point2D, anchor: Point2D | null = null, excludeWallId?: string): Point2D {
    const eps = excludeWallId
      ? levelWalls.filter(w => w.id !== excludeWallId).flatMap(w => [w.a, w.b])
      : wallEndpoints;
    return snapPoint(raw, {
      gridM,
      endpoints: eps,
      endpointRadiusM: Math.max(0.2, gridM * 0.9),
      anchor,
      ortho,
    });
  }

  function handleWheel(event: WheelEvent) {
    event.preventDefault();
    const factor = event.deltaY > 0 ? 1.14 : 0.88;
    const [mx, my] = clientToWorld(event.clientX, event.clientY);
    const nextW = Math.max(3, Math.min(120, view.w * factor));
    const nextH = Math.max(2.5, Math.min(90, view.h * factor));
    const rx = (mx - view.x) / view.w;
    const ry = (my - view.y) / view.h;
    view = { x: mx - rx * nextW, y: my - ry * nextH, w: nextW, h: nextH };
  }

  function handlePointerDown(event: PointerEvent) {
    if (event.button === 1 || (event.button === 0 && event.altKey)) {
      dragState = { kind: 'pan', startClient: [event.clientX, event.clientY], startView: { x: view.x, y: view.y } };
      (event.currentTarget as Element).setPointerCapture(event.pointerId);
      return;
    }
    if (event.button === 2) {
      wallStart = null;
      rectStart = null;
      polyPoints = [];
      return;
    }
    if (event.button !== 0) return;

    const raw = clientToWorld(event.clientX, event.clientY);

    if (tool === 'calibrate') {
      calPoints = [...calPoints.slice(-1), raw];
      return;
    }

    if (tool === 'wall') {
      const pt = snappedWorld(raw, wallStart);
      if (!wallStart) {
        wallStart = pt;
      } else if (distanceM(wallStart, pt) >= 0.05) {
        pushUndo();
        const wall: Wall = {
          id: uid('w'),
          level_id: activeLevelId,
          a: wallStart,
          b: pt,
          thickness_m: wallKind === 'exterior' ? 0.24 : wallKind === 'fence' ? 0.08 : 0.14,
          kind: wallKind,
          openings: [],
        };
        draft.walls = [...draft.walls, wall];
        selection = { type: 'wall', id: wall.id };
        wallStart = pt;
      }
      return;
    }

    if (tool === 'door' || tool === 'window' || tool === 'passage') {
      if (hoveredOpeningPos) {
        const wall = draft.walls.find(w => w.id === hoveredOpeningPos!.wallId);
        if (wall) {
          addOpeningToWall(wall, tool, hoveredOpeningPos.offsetM);
        }
      }
      return;
    }

    if (tool === 'zone_rect') {
      const pt = snappedWorld(raw);
      if (!rectStart) {
        rectStart = pt;
      } else {
        const x1 = Math.min(rectStart[0], pt[0]);
        const y1 = Math.min(rectStart[1], pt[1]);
        const x2 = Math.max(rectStart[0], pt[0]);
        const y2 = Math.max(rectStart[1], pt[1]);
        if (x2 - x1 >= 0.2 && y2 - y1 >= 0.2) {
          createZone([[x1, y1], [x2, y1], [x2, y2], [x1, y2]]);
        }
        rectStart = null;
      }
      return;
    }

    if (tool === 'zone_poly') {
      const pt = snappedWorld(raw, polyPoints.at(-1) ?? null);
      if (polyPoints.length >= 3 && distanceM(pt, polyPoints[0]) <= Math.max(0.25, gridM * 1.2)) {
        createZone(polyPoints);
        polyPoints = [];
      } else {
        polyPoints = [...polyPoints, pt];
      }
      return;
    }

    if (tool === 'fixture') {
      const pt = snappedWorld(raw);
      pushUndo();
      const defaults: Partial<Record<FixtureKind, [number, number, string]>> = {
        stairs: [1.1, 2.8, 'Stairs'],
        rack: [0.8, 0.9, 'Rack'],
        panel: [0.6, 0.4, 'Panel'],
        table: [1.6, 0.9, 'Table'],
        desk: [1.5, 0.75, 'Desk'],
        shelf: [1.2, 0.45, 'Shelf'],
        cabinet: [1.0, 0.55, 'Cabinet'],
        bed: [1.8, 2.1, 'Bed'],
        counter: [2.2, 0.65, 'Counter'],
        tree: [2.4, 2.4, 'Tree'],
      };
      const [w, h, lbl] = defaults[fixtureKind] ?? [1.0, 1.0, fixtureKind];
      const fix: Fixture = {
        id: uid('fix'),
        level_id: activeLevelId,
        kind: fixtureKind,
        label: lbl,
        x_m: roundM(pt[0] - w / 2, 0.05),
        y_m: roundM(pt[1] - h / 2, 0.05),
        width_m: w,
        height_m: h,
        rotation_deg: 0,
        connects_level_id: null,
      };
      draft.fixtures = [...draft.fixtures, fix];
      selection = { type: 'fixture', id: fix.id };
      return;
    }

    if (tool === 'select') {
      // Only reached when clicking empty canvas background (all selectable elements stopPropagation)
      selection = null;
      dragState = { kind: 'pan', startClient: [event.clientX, event.clientY], startView: { x: view.x, y: view.y } };
      (event.currentTarget as Element).setPointerCapture(event.pointerId);
    }
  }

  function addOpeningToWall(wall: Wall, kind: Opening['kind'], centerOffsetM?: number) {
    const len = distanceM(wall.a, wall.b);
    const defaultWidth = kind === 'door' ? 0.9 : kind === 'window' ? 1.4 : 1.2;
    const width = roundM(Math.min(defaultWidth, Math.max(0.4, len - 0.15)), 0.05);
    if (width <= 0.2 || len < 0.45) return;
    const targetCenter = centerOffsetM ?? len / 2;
    const offset = roundM(Math.max(0.05, Math.min(len - width - 0.05, targetCenter - width / 2)), 0.05);
    if (offset + width > len + 1e-3) return;
    pushUndo();
    const op: Opening = {
      id: uid('op'),
      kind,
      offset_m: offset,
      width_m: width,
      swing: kind === 'door' ? 'in-left' : 'none',
    };
    wall.openings = [...wall.openings, op];
    draft.walls = [...draft.walls];
    selection = { type: 'wall', id: wall.id };
  }

  function createZone(polygon: Point2D[]) {
    const center = polygonCentroid(polygon);
    const containing = levelZones
      .filter(z => {
        const [px, py] = center;
        let inside = false;
        for (let i = 0, j = z.polygon.length - 1; i < z.polygon.length; j = i++) {
          const [xi, yi] = z.polygon[i];
          const [xj, yj] = z.polygon[j];
          if (((yi > py) !== (yj > py)) && (px < ((xj - xi) * (py - yi)) / (yj - yi) + xi)) inside = !inside;
        }
        return inside;
      })
      .sort((a, b) => polygonAreaM2(a.polygon) - polygonAreaM2(b.polygon));

    const parentId = containing[0]?.id ?? null;
    const baseNum = levelZones.length + 1;
    const name = parentId ? `Subzone ${baseNum}` : `Zone ${baseNum}`;
    let slug = slugifySegment(name);
    const existingSlugs = new Set(
      levelZones.filter(z => z.parent_id === parentId).map(z => z.slug),
    );
    let suffix = 2;
    while (existingSlugs.has(slug)) {
      slug = `${slugifySegment(name)}_${suffix++}`;
    }

    pushUndo();
    const zone: Zone = {
      id: uid('z'),
      level_id: activeLevelId,
      parent_id: parentId,
      slug,
      name,
      kind: activeLevel?.building_id ? (parentId ? 'furniture' : 'living') : 'garden',
      polygon,
      color: null,
    };
    draft.zones = [...draft.zones, zone];
    selection = { type: 'zone', id: zone.id };
  }

  function handlePointerMove(event: PointerEvent) {
    const raw = clientToWorld(event.clientX, event.clientY);
    const anchor = tool === 'wall' ? wallStart : tool === 'zone_poly' ? (polyPoints.at(-1) ?? null) : null;
    cursorM = snappedWorld(raw, anchor);

    if (dragState) {
      const ds = dragState;
      if (ds.kind === 'pan' && svgEl) {
        const rect = svgEl.getBoundingClientRect();
        const scale = Math.max(view.w / rect.width, view.h / rect.height);
        const dx = (event.clientX - ds.startClient[0]) * scale;
        const dy = (event.clientY - ds.startClient[1]) * scale;
        view = { ...view, x: ds.startView.x - dx, y: ds.startView.y - dy };
      } else if (ds.kind === 'fixture') {
        const fix = draft.fixtures.find(f => f.id === ds.id);
        if (fix) {
          const snapped = snappedWorld([raw[0] - ds.offsetX, raw[1] - ds.offsetY]);
          const nx = roundM(snapped[0], 0.05);
          const ny = roundM(snapped[1], 0.05);
          if (nx !== fix.x_m || ny !== fix.y_m) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            fix.x_m = nx;
            fix.y_m = ny;
            draft.fixtures = [...draft.fixtures];
          }
        }
      } else if (ds.kind === 'wall_end') {
        const wall = draft.walls.find(w => w.id === ds.id);
        if (wall) {
          const other = ds.end === 'a' ? wall.b : wall.a;
          const snapped = snappedWorld(raw, other, wall.id);
          if (distanceM(other, snapped) >= 0.1 && (snapped[0] !== wall[ds.end][0] || snapped[1] !== wall[ds.end][1])) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            wall[ds.end] = snapped;
            const newLen = distanceM(wall.a, wall.b);
            wall.openings = wall.openings.filter(op => op.offset_m + op.width_m <= newLen + 1e-3);
            draft.walls = [...draft.walls];
          }
        }
      } else if (ds.kind === 'wall_body') {
        const wall = draft.walls.find(w => w.id === ds.id);
        if (wall) {
          const step = gridM > 0 ? gridM : 0.05;
          const dx = roundM(raw[0] - ds.startWorld[0], step);
          const dy = roundM(raw[1] - ds.startWorld[1], step);
          if (Math.abs(dx) > 1e-4 || Math.abs(dy) > 1e-4) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            wall.a = [roundM(ds.origA[0] + dx, 0.01), roundM(ds.origA[1] + dy, 0.01)];
            wall.b = [roundM(ds.origB[0] + dx, 0.01), roundM(ds.origB[1] + dy, 0.01)];
            draft.walls = [...draft.walls];
          }
        }
      } else if (ds.kind === 'zone_vertex') {
        const zone = draft.zones.find(z => z.id === ds.id);
        if (zone && zone.polygon[ds.index]) {
          const snapped = snappedWorld(raw);
          const cur = zone.polygon[ds.index];
          if (snapped[0] !== cur[0] || snapped[1] !== cur[1]) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            zone.polygon[ds.index] = snapped;
            zone.polygon = [...zone.polygon];
            draft.zones = [...draft.zones];
          }
        }
      } else if (ds.kind === 'zone_body') {
        const zone = draft.zones.find(z => z.id === ds.id);
        if (zone) {
          const step = gridM > 0 ? gridM : 0.05;
          const dx = roundM(raw[0] - ds.startWorld[0], step);
          const dy = roundM(raw[1] - ds.startWorld[1], step);
          if (Math.abs(dx) > 1e-4 || Math.abs(dy) > 1e-4) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            zone.polygon = ds.origPoly.map(([x, y]) => [roundM(x + dx, 0.01), roundM(y + dy, 0.01)]);
            draft.zones = [...draft.zones];
          }
        }
      } else if (ds.kind === 'building_body') {
        const bld = draft.buildings.find(b => b.id === ds.id);
        if (bld) {
          const step = gridM > 0 ? gridM : 0.1;
          const nx = roundM(raw[0] - ds.offsetX, step);
          const ny = roundM(raw[1] - ds.offsetY, step);
          if (nx !== bld.origin_m[0] || ny !== bld.origin_m[1]) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            bld.origin_m = [nx, ny];
            draft.buildings = [...draft.buildings];
          }
        }
      } else if (ds.kind === 'building_vertex') {
        const bld = draft.buildings.find(b => b.id === ds.id);
        if (bld && bld.footprint[ds.index]) {
          const localRaw = ds.inLocalFrame ? raw : siteToLocal(raw, bld);
          const snapped = snappedWorld(localRaw);
          const cur = bld.footprint[ds.index];
          if (snapped[0] !== cur[0] || snapped[1] !== cur[1]) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            bld.footprint[ds.index] = snapped;
            bld.footprint = [...bld.footprint];
            draft.buildings = [...draft.buildings];
          }
        }
      } else if (ds.kind === 'level_vertex') {
        const lvl = draft.levels.find(l => l.id === ds.id);
        if (lvl?.footprint && lvl.footprint[ds.index]) {
          const snapped = snappedWorld(raw);
          const cur = lvl.footprint[ds.index];
          if (snapped[0] !== cur[0] || snapped[1] !== cur[1]) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            lvl.footprint[ds.index] = snapped;
            lvl.footprint = [...lvl.footprint];
            draft.levels = [...draft.levels];
          }
        }
      }
      return;
    }

    // Hover wall projection for door / window / passage tools
    if (tool === 'door' || tool === 'window' || tool === 'passage') {
      let best: { wallId: string; offsetM: number; pt: Point2D; dist: number } | null = null;
      for (const wall of levelWalls) {
        const proj = projectPointOnWall(raw, wall);
        if (proj.distanceM <= 0.45 && (!best || proj.distanceM < best.dist)) {
          best = { wallId: wall.id, offsetM: proj.offsetM, pt: proj.projected, dist: proj.distanceM };
        }
      }
      hoveredWallId = best?.wallId ?? null;
      hoveredOpeningPos = best ? { wallId: best.wallId, offsetM: best.offsetM, pt: best.pt } : null;
    } else {
      hoveredWallId = null;
      hoveredOpeningPos = null;
    }
  }

  function handlePointerUp() {
    dragState = null;
  }

  function handleDblClick() {
    if (tool === 'zone_poly' && polyPoints.length >= 3) {
      createZone(polyPoints);
      polyPoints = [];
    }
  }

  function deleteSelected() {
    if (!selection) return;
    if (selection.type === 'building') {
      deleteBuilding(selection.id);
      return;
    }
    pushUndo();
    if (selection.type === 'wall') {
      draft.walls = draft.walls.filter(w => w.id !== selection!.id);
    } else if (selection.type === 'zone') {
      const id = selection.id;
      draft.zones = draft.zones
        .filter(z => z.id !== id)
        .map(z => z.parent_id === id ? { ...z, parent_id: null } : z);
    } else if (selection.type === 'fixture') {
      draft.fixtures = draft.fixtures.filter(f => f.id !== selection!.id);
    }
    selection = null;
  }

  function deleteLevel(levelId: string) {
    if (draft.levels.length <= 1) return;
    pushUndo();
    draft.levels = draft.levels.filter(l => l.id !== levelId);
    draft.walls = draft.walls.filter(w => w.level_id !== levelId);
    draft.zones = draft.zones.filter(z => z.level_id !== levelId);
    draft.fixtures = draft.fixtures
      .filter(f => f.level_id !== levelId)
      .map(f => f.connects_level_id === levelId ? { ...f, connects_level_id: null } : f);
    if (activeLevelId === levelId) {
      activeLevelId = draft.levels[0]?.id ?? '';
    }
    selection = null;
  }

  function deleteBuilding(buildingId: string) {
    const bLevelIds = new Set(draft.levels.filter(l => l.building_id === buildingId).map(l => l.id));
    if (draft.levels.length - bLevelIds.size < 1) {
      // Ensure at least an outdoor level remains
      saveError = 'Keep at least one level in the plan (or use Delete plan to clear everything).';
      return;
    }
    pushUndo();
    draft.buildings = draft.buildings.filter(b => b.id !== buildingId);
    draft.levels = draft.levels.filter(l => !bLevelIds.has(l.id));
    draft.walls = draft.walls.filter(w => !bLevelIds.has(w.level_id));
    draft.zones = draft.zones.filter(z => !bLevelIds.has(z.level_id));
    draft.fixtures = draft.fixtures
      .filter(f => !bLevelIds.has(f.level_id))
      .map(f => (f.connects_level_id && bLevelIds.has(f.connects_level_id)) ? { ...f, connects_level_id: null } : f);
    if (bLevelIds.has(activeLevelId)) {
      activeLevelId = draft.levels[0]?.id ?? '';
    }
    selection = null;
  }

  function resizeBuildingFootprint(bld: Building, nextW: number, nextH: number) {
    if (!Number.isFinite(nextW) || !Number.isFinite(nextH) || nextW < 1 || nextH < 1) return;
    const oldBounds = buildingBounds(bld);
    if (oldBounds.width <= 0 || oldBounds.height <= 0) return;
    pushUndo();
    bld.footprint = [
      [oldBounds.minX, oldBounds.minY],
      [roundM(oldBounds.minX + nextW, 0.05), oldBounds.minY],
      [roundM(oldBounds.minX + nextW, 0.05), roundM(oldBounds.minY + nextH, 0.05)],
      [oldBounds.minX, roundM(oldBounds.minY + nextH, 0.05)],
    ];
    draft.buildings = [...draft.buildings];
  }

  function insertBuildingCorner(bld: Building, afterIndex: number, startDragInLocal?: boolean) {
    const a = bld.footprint[afterIndex];
    const b = bld.footprint[(afterIndex + 1) % bld.footprint.length];
    const mid: Point2D = [roundM((a[0] + b[0]) / 2, 0.05), roundM((a[1] + b[1]) / 2, 0.05)];
    pushUndo();
    bld.footprint = [
      ...bld.footprint.slice(0, afterIndex + 1),
      mid,
      ...bld.footprint.slice(afterIndex + 1),
    ];
    draft.buildings = [...draft.buildings];
    if (startDragInLocal !== undefined) {
      dragState = { kind: 'building_vertex', id: bld.id, index: afterIndex + 1, inLocalFrame: startDragInLocal, moved: true };
    }
  }

  function removeBuildingCorner(bld: Building, index: number) {
    if (bld.footprint.length <= 3) return;
    pushUndo();
    bld.footprint = bld.footprint.filter((_, i) => i !== index);
    draft.buildings = [...draft.buildings];
  }

  function insertZoneCorner(zone: Zone, afterIndex: number) {
    const a = zone.polygon[afterIndex];
    const b = zone.polygon[(afterIndex + 1) % zone.polygon.length];
    const mid: Point2D = [roundM((a[0] + b[0]) / 2, 0.05), roundM((a[1] + b[1]) / 2, 0.05)];
    pushUndo();
    zone.polygon = [
      ...zone.polygon.slice(0, afterIndex + 1),
      mid,
      ...zone.polygon.slice(afterIndex + 1),
    ];
    draft.zones = [...draft.zones];
    dragState = { kind: 'zone_vertex', id: zone.id, index: afterIndex + 1, moved: true };
  }

  function removeZoneCorner(zone: Zone, index: number) {
    if (zone.polygon.length <= 3) return;
    pushUndo();
    zone.polygon = zone.polygon.filter((_, i) => i !== index);
    draft.zones = [...draft.zones];
  }

  function syncExteriorWallsToFootprint(bld: Building, onlyActiveLevel: boolean) {
    const targetLevels = onlyActiveLevel && activeLevel?.building_id === bld.id
      ? [activeLevel]
      : draft.levels.filter(l => l.building_id === bld.id);
    if (!targetLevels.length || bld.footprint.length < 3) return;
    const targetIds = new Set(targetLevels.map(l => l.id));
    pushUndo();
    const kept = draft.walls.filter(w => !(targetIds.has(w.level_id) && w.kind === 'exterior'));
    const created: Wall[] = [];
    for (const lvl of targetLevels) {
      const fp = effectiveLevelFootprint(lvl, bld) ?? bld.footprint;
      for (let i = 0; i < fp.length; i++) {
        const a: Point2D = [fp[i][0], fp[i][1]];
        const b: Point2D = [fp[(i + 1) % fp.length][0], fp[(i + 1) % fp.length][1]];
        if (distanceM(a, b) < 0.05) continue;
        created.push({
          id: uid('w'),
          level_id: lvl.id,
          a,
          b,
          thickness_m: 0.24,
          kind: 'exterior',
          openings: [],
        });
      }
    }
    draft.walls = [...kept, ...created];
  }

  function startCustomLevelFootprint(lvl: Level, bld: Building) {
    if (!lvl.footprint || lvl.footprint.length < 3) {
      pushUndo();
      lvl.footprint = bld.footprint.map(p => [...p]);
      draft.levels = [...draft.levels];
    }
    selection = { type: 'level_footprint', id: lvl.id };
  }

  function insertLevelCorner(lvl: Level, afterIndex: number, startDrag = false) {
    if (!lvl.footprint) return;
    const a = lvl.footprint[afterIndex];
    const b = lvl.footprint[(afterIndex + 1) % lvl.footprint.length];
    const mid: Point2D = [roundM((a[0] + b[0]) / 2, 0.05), roundM((a[1] + b[1]) / 2, 0.05)];
    pushUndo();
    lvl.footprint = [
      ...lvl.footprint.slice(0, afterIndex + 1),
      mid,
      ...lvl.footprint.slice(afterIndex + 1),
    ];
    draft.levels = [...draft.levels];
    if (startDrag) {
      dragState = { kind: 'level_vertex', id: lvl.id, index: afterIndex + 1, moved: true };
    }
  }

  function removeLevelCorner(lvl: Level, index: number) {
    if (!lvl.footprint || lvl.footprint.length <= 3) return;
    pushUndo();
    lvl.footprint = lvl.footprint.filter((_, i) => i !== index);
    draft.levels = [...draft.levels];
  }

  function polyBounds(poly: Point2D[]) {
    const xs = poly.map(p => p[0]);
    const ys = poly.map(p => p[1]);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    return { minX, minY, maxX, maxY, width: roundM(maxX - minX, 0.05), height: roundM(maxY - minY, 0.05) };
  }

  function setLevelFootprintRect(lvl: Level, minX: number, minY: number, width: number, height: number) {
    if (!Number.isFinite(width) || !Number.isFinite(height) || width < 1 || height < 1) return;
    pushUndo();
    lvl.footprint = [
      [roundM(minX, 0.05), roundM(minY, 0.05)],
      [roundM(minX + width, 0.05), roundM(minY, 0.05)],
      [roundM(minX + width, 0.05), roundM(minY + height, 0.05)],
      [roundM(minX, 0.05), roundM(minY + height, 0.05)],
    ];
    draft.levels = [...draft.levels];
  }

  function resetLevelFootprint(lvl: Level) {
    pushUndo();
    lvl.footprint = null;
    draft.levels = [...draft.levels];
    selection = null;
  }

  function updateWallLength(wall: Wall, rawVal: string) {
    const num = Number(rawVal);
    if (!Number.isFinite(num) || num < 0.1) return;
    pushUndo();
    const resized = resizeWallToLength(wall, num);
    draft.walls = draft.walls.map(w => w.id === wall.id ? resized : w);
  }

  function zoneBounds(zone: Zone) {
    const xs = zone.polygon.map(p => p[0]);
    const ys = zone.polygon.map(p => p[1]);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    return { minX, minY, maxX, maxY, width: roundM(maxX - minX, 0.01), height: roundM(maxY - minY, 0.01) };
  }

  function isAxisAlignedRect(poly: Point2D[]): boolean {
    if (poly.length !== 4) return false;
    const xs = new Set(poly.map(p => roundM(p[0], 0.01)));
    const ys = new Set(poly.map(p => roundM(p[1], 0.01)));
    return xs.size === 2 && ys.size === 2;
  }

  function resizeRectZone(zone: Zone, nextW: number, nextH: number) {
    if (!Number.isFinite(nextW) || !Number.isFinite(nextH) || nextW < 0.2 || nextH < 0.2) return;
    const b = zoneBounds(zone);
    pushUndo();
    zone.polygon = [
      [b.minX, b.minY],
      [roundM(b.minX + nextW, 0.01), b.minY],
      [roundM(b.minX + nextW, 0.01), roundM(b.minY + nextH, 0.01)],
      [b.minX, roundM(b.minY + nextH, 0.01)],
    ];
    draft.zones = [...draft.zones];
  }

  function splitLongestZoneEdge(zone: Zone) {
    if (zone.polygon.length < 3) return;
    let bestIdx = 0;
    let bestLen = -1;
    for (let i = 0; i < zone.polygon.length; i++) {
      const a = zone.polygon[i];
      const b = zone.polygon[(i + 1) % zone.polygon.length];
      const len = distanceM(a, b);
      if (len > bestLen) {
        bestLen = len;
        bestIdx = i;
      }
    }
    const a = zone.polygon[bestIdx];
    const b = zone.polygon[(bestIdx + 1) % zone.polygon.length];
    const mid: Point2D = [roundM((a[0] + b[0]) / 2, 0.05), roundM((a[1] + b[1]) / 2, 0.05)];
    pushUndo();
    zone.polygon = [
      ...zone.polygon.slice(0, bestIdx + 1),
      mid,
      ...zone.polygon.slice(bestIdx + 1),
    ];
    draft.zones = [...draft.zones];
  }

  function addBuilding() {
    const name = newBuildingName.trim() || 'Building';
    const w = Math.max(1, Number(newBuildingW) || 6);
    const h = Math.max(1, Number(newBuildingH) || 5);
    pushUndo();
    const bId = uid('bld');
    const lId = uid('lvl');
    const bld: Building = {
      id: bId,
      name,
      origin_m: [roundM(draft.site.width_m / 2 - w / 2, 0.5), roundM(draft.site.height_m / 2 - h / 2, 0.5)],
      rotation_deg: 0,
      footprint: [[0, 0], [w, 0], [w, h], [0, h]],
    };
    const lvl: Level = {
      id: lId,
      building_id: bId,
      name: `${name} — 1st Floor`,
      ordinal: 0,
      elevation_m: 0,
      ceiling_height_m: 2.4,
      path_prefix: [slugifySegment(`${name}_1st`)],
    };
    const perimeter: Wall[] = [
      { id: uid('w'), level_id: lId, a: [0, 0], b: [w, 0], thickness_m: 0.24, kind: 'exterior', openings: [] },
      { id: uid('w'), level_id: lId, a: [w, 0], b: [w, h], thickness_m: 0.24, kind: 'exterior', openings: [] },
      { id: uid('w'), level_id: lId, a: [w, h], b: [0, h], thickness_m: 0.24, kind: 'exterior', openings: [] },
      { id: uid('w'), level_id: lId, a: [0, h], b: [0, 0], thickness_m: 0.24, kind: 'exterior', openings: [] },
    ];
    draft.buildings = [...draft.buildings, bld];
    draft.levels = [...draft.levels, lvl];
    draft.walls = [...draft.walls, ...perimeter];
    activeLevelId = lId;
    showAddBuilding = false;
  }

  function addLevel() {
    const name = newLevelName.trim() || floorLabel(Number(newLevelOrdinal) || 0);
    const bId = newLevelBuildingId || null;
    const prefix = newLevelPrefix
      .split('.')
      .map(s => slugifySegment(s))
      .filter(Boolean);
    pushUndo();
    const lId = uid('lvl');
    const lvl: Level = {
      id: lId,
      building_id: bId,
      name,
      ordinal: Number(newLevelOrdinal) || 0,
      elevation_m: Number(newLevelElevation) || 0,
      ceiling_height_m: bId ? 2.4 : null,
      path_prefix: prefix.length ? prefix : [slugifySegment(name)],
    };
    draft.levels = [...draft.levels, lvl];
    const bld = bId ? draft.buildings.find(b => b.id === bId) : null;
    if (bld && bld.footprint.length >= 3) {
      const fp = bld.footprint;
      const extWalls: Wall[] = fp.map((pt, i) => ({
        id: uid('w'),
        level_id: lId,
        a: [...pt],
        b: [...fp[(i + 1) % fp.length]],
        thickness_m: 0.24,
        kind: 'exterior',
        openings: [],
      }));
      draft.walls = [...draft.walls, ...extWalls];
    }
    activeLevelId = lId;
    showAddLevel = false;
  }

  function handleBlueprintUpload(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    if (blueprintUrl) URL.revokeObjectURL(blueprintUrl);
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      blueprintNatSize = { w: img.naturalWidth || 1000, h: img.naturalHeight || 700 };
      const targetW = activeBuilding ? buildingBounds(activeBuilding).width : draft.site.width_m;
      blueprintScale = targetW / blueprintNatSize.w;
      blueprintOffset = [0, 0];
      blueprintUrl = url;
    };
    img.src = url;
  }

  function applyCalibration() {
    if (calPoints.length < 2) return;
    const measured = distanceM(calPoints[0], calPoints[1]);
    const actual = Number(calKnownMeters);
    if (measured > 1e-4 && Number.isFinite(actual) && actual > 0) {
      blueprintScale = blueprintScale * (actual / measured);
      calPoints = [];
      tool = 'select';
    }
  }

  async function handleSave() {
    saveError = '';
    if (validationErrors.length > 0) {
      saveError = validationErrors[0];
      return;
    }
    saving = true;
    try {
      await onSave(structuredClone($state.snapshot(draft)));
      dirty = false;
    } catch (err) {
      saveError = err instanceof Error ? err.message : 'Failed to save floor plan';
    } finally {
      saving = false;
    }
  }

  onMount(() => {
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
      } else if (e.key === 'Escape') {
        wallStart = null;
        rectStart = null;
        polyPoints = [];
        if (tool !== 'select') tool = 'select';
        else selection = null;
      } else if (e.key === 'Delete' || e.key === 'Backspace') {
        if (selection) {
          e.preventDefault();
          deleteSelected();
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
      if (blueprintUrl) URL.revokeObjectURL(blueprintUrl);
    };
  });
</script>

<section class="fp-editor-shell card">
  <header class="fp-editor-topbar">
    <div class="fp-editor-top-left">
      <span class="tag status-warn">Edit mode</span>
      <select aria-label="Active level" bind:value={activeLevelId}>
        {#each draft.levels as lvl (lvl.id)}
          {@const bName = lvl.building_id ? draft.buildings.find(b => b.id === lvl.building_id)?.name : null}
          <option value={lvl.id}>
            {bName ? `${bName} · ` : ''}{lvl.name} ({lvl.building_id ? floorLabel(lvl.ordinal) : 'Outdoor'})
          </option>
        {/each}
      </select>
      <button type="button" class="light fp-btn-sm" onclick={() => { showAddBuilding = !showAddBuilding; showAddLevel = false; }}>+ Building</button>
      <button type="button" class="light fp-btn-sm" onclick={openAddLevel}>+ Story</button>
    </div>

    <div class="fp-editor-top-mid">
      <label class="fp-inline-ctl">
        Snap
        <select bind:value={gridM}>
          <option value={0.05}>5 cm</option>
          <option value={0.1}>10 cm</option>
          <option value={0.25}>25 cm</option>
          <option value={0.5}>50 cm</option>
          <option value={0}>Off</option>
        </select>
      </label>
      <label class="fp-inline-ctl">
        <input type="checkbox" bind:checked={ortho} /> Ortho 45°
      </label>
      <button type="button" class="light fp-btn-sm" onclick={undo} disabled={!undoStack.length} title="Undo (Ctrl+Z)">↶ Undo</button>
      <button type="button" class="light fp-btn-sm" onclick={redo} disabled={!redoStack.length} title="Redo (Ctrl+Shift+Z)">↷ Redo</button>
      <button type="button" class="light fp-btn-sm" onclick={fitLevel}>Fit</button>
    </div>

    <div class="fp-editor-top-right">
      {#if validationErrors.length > 0}
        <span class="tag status-error" title={validationErrors.join('\n')}>{validationErrors.length} issue{validationErrors.length === 1 ? '' : 's'}</span>
      {:else}
        <span class="tag status-ok">Valid plan</span>
      {/if}
      {#if onDeletePlan}
        <button type="button" class="danger fp-btn-sm" onclick={onDeletePlan} disabled={saving}>Delete plan</button>
      {/if}
      <button type="button" class="light fp-btn-sm" onclick={onCancel} disabled={saving}>Exit editor</button>
      <button type="button" class="primary fp-btn-sm" onclick={handleSave} disabled={saving || validationErrors.length > 0}>
        {saving ? 'Saving…' : dirty ? 'Save floor plan*' : 'Save floor plan'}
      </button>
    </div>
  </header>

  {#if saveError}
    <p class="error fp-banner-msg" role="alert">{saveError}</p>
  {/if}

  {#if showAddBuilding}
    <div class="fp-quick-popover">
      <strong>New building</strong>
      <label>Name <input type="text" bind:value={newBuildingName} /></label>
      <label>Width (m) <input type="number" step="0.5" min="1" bind:value={newBuildingW} /></label>
      <label>Depth (m) <input type="number" step="0.5" min="1" bind:value={newBuildingH} /></label>
      <button type="button" class="primary fp-btn-sm" onclick={addBuilding}>Create building</button>
      <button type="button" class="light fp-btn-sm" onclick={() => showAddBuilding = false}>Cancel</button>
    </div>
  {/if}

  {#if showAddLevel}
    <div class="fp-quick-popover">
      <div class="fp-quick-popover-row">
        <strong>New story / level</strong>
        <label>Building
          <select value={newLevelBuildingId} onchange={e => { newLevelBuildingId = e.currentTarget.value; suggestStoryDefaults(newLevelBuildingId); }}>
            <option value="">Outdoor / Site</option>
            {#each draft.buildings as b (b.id)}<option value={b.id}>{b.name}</option>{/each}
          </select>
        </label>
        <label>Floor
          <select value={String(newLevelOrdinal)} onchange={e => suggestStoryDefaults(newLevelBuildingId, Number(e.currentTarget.value))}>
            {#each FLOOR_OPTIONS as opt (opt.ordinal)}
              <option value={String(opt.ordinal)}>{opt.label}</option>
            {/each}
          </select>
        </label>
        <label>Name <input type="text" bind:value={newLevelName} /></label>
        <label>Elevation (m) <input type="number" step="0.1" bind:value={newLevelElevation} /></label>
        <label>Path prefix <input type="text" class="mono" bind:value={newLevelPrefix} /></label>
        <button type="button" class="primary fp-btn-sm" onclick={addLevel} disabled={Boolean(duplicateStoryWarning)}>Create story</button>
        <button type="button" class="light fp-btn-sm" onclick={() => showAddLevel = false}>Cancel</button>
      </div>
      <div class="fp-quick-popover-help">
        <span class="muted">Norwegian floor numbering: <strong>1st floor</strong> = ground level, <strong>2nd floor</strong> = one floor up, <strong>Basement</strong> = below ground.</span>
        {#if duplicateStoryWarning}
          <span class="fp-validation-err">{duplicateStoryWarning}</span>
        {/if}
      </div>
    </div>
  {/if}

  <div class="fp-editor-workspace">
    <!-- Left Tool Palette -->
    <aside class="fp-tool-dock" aria-label="Drawing tools">
      <div class="fp-tool-group">
        <span class="fp-tool-heading">Tools</span>
        {#each [
          ['select', 'Select / Edit'],
          ['wall', 'Draw wall'],
          ['door', 'Add door'],
          ['window', 'Add window'],
          ['passage', 'Add passage'],
          ['zone_rect', 'Zone (Rect)'],
          ['zone_poly', 'Zone (Poly)'],
          ['fixture', 'Add fixture'],
        ] as [id, label]}
          <button
            type="button"
            class="fp-tool-btn"
            class:active={tool === id}
            onclick={() => { tool = id as Tool; wallStart = null; rectStart = null; polyPoints = []; }}
          >
            {label}
          </button>
        {/each}
      </div>

      {#if tool === 'select'}
        <p class="muted fp-tool-tip">Click any wall, zone, fixture, or building to edit, drag handles, or press Delete.</p>
      {/if}

      {#if tool === 'wall'}
        <div class="fp-tool-group">
          <span class="fp-tool-heading">Wall type</span>
          <select bind:value={wallKind}>
            <option value="exterior">Exterior (24 cm)</option>
            <option value="interior">Interior (14 cm)</option>
            <option value="fence">Fence (8 cm)</option>
            <option value="retaining">Retaining</option>
          </select>
          <p class="muted fp-tool-tip">Click points to draw wall chain. Right-click or Esc stops.</p>
        </div>
      {/if}

      {#if tool === 'fixture'}
        <div class="fp-tool-group">
          <span class="fp-tool-heading">Fixture kind</span>
          <select bind:value={fixtureKind}>
            {#each FIXTURE_KINDS as fk}<option value={fk}>{fk}</option>{/each}
          </select>
          <p class="muted fp-tool-tip">Click on plan to place fixture.</p>
        </div>
      {/if}

      <div class="fp-tool-group">
        <span class="fp-tool-heading">Blueprint trace</span>
        <label class="fp-upload-btn">
          Load image
          <input type="file" accept="image/*" onchange={handleBlueprintUpload} hidden />
        </label>
        {#if blueprintUrl}
          <label class="fp-tool-tip">
            Opacity ({Math.round(blueprintOpacity * 100)}%)
            <input type="range" min="0.05" max="0.85" step="0.05" bind:value={blueprintOpacity} />
          </label>
          <button
            type="button"
            class="fp-tool-btn"
            class:active={tool === 'calibrate'}
            onclick={() => { tool = 'calibrate'; calPoints = []; }}
          >
            2-point scale
          </button>
          {#if tool === 'calibrate'}
            <p class="muted fp-tool-tip">Click 2 ends of a known wall ({calPoints.length}/2).</p>
            {#if calPoints.length === 2}
              <label class="fp-tool-tip">Known length (m)
                <input type="number" step="0.1" bind:value={calKnownMeters} />
              </label>
              <button type="button" class="primary fp-btn-sm" onclick={applyCalibration}>Apply scale</button>
            {/if}
          {/if}
          <button type="button" class="text-button danger-link" onclick={() => { blueprintUrl = null; calPoints = []; }}>Remove trace</button>
        {/if}
      </div>
    </aside>

    <!-- Center Metric Canvas -->
    <div class="fp-editor-canvas-wrap">
      <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
      <svg
        bind:this={svgEl}
        class="fp-svg fp-editor-svg"
        class:cursor-cross={tool !== 'select'}
        viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
        onwheel={handleWheel}
        onpointerdown={handlePointerDown}
        onpointermove={handlePointerMove}
        onpointerup={handlePointerUp}
        ondblclick={handleDblClick}
        oncontextmenu={e => { e.preventDefault(); wallStart = null; rectStart = null; polyPoints = []; }}
        role="application"
        aria-label="Floor plan CAD editor canvas"
      >
        <defs>
          <pattern id="fp-ed-grid-sm" width="0.5" height="0.5" patternUnits="userSpaceOnUse">
            <path d="M 0.5 0 L 0 0 0 0.5" fill="none" stroke="#e4ecee" stroke-width="0.018" />
          </pattern>
          <pattern id="fp-ed-grid-lg" width="2" height="2" patternUnits="userSpaceOnUse">
            <rect width="2" height="2" fill="url(#fp-ed-grid-sm)" />
            <path d="M 2 0 L 0 0 0 2" fill="none" stroke="#cfdce0" stroke-width="0.032" />
          </pattern>
          <pattern id="fp-ed-roof-hatch" width="0.7" height="0.7" patternUnits="userSpaceOnUse" patternTransform="rotate(35)">
            <rect width="0.7" height="0.7" fill="#e9eff0" />
            <line x1="0" y1="0" x2="0" y2="0.7" stroke="#cfdadd" stroke-width="0.09" />
          </pattern>
        </defs>

        <!-- Background architectural paper & metric grid -->
        <rect x={view.x - 50} y={view.y - 50} width={view.w + 100} height={view.h + 100} fill="#fafaf6" />
        <rect x={-20} y={-20} width={draft.site.width_m + 60} height={draft.site.height_m + 60} fill="url(#fp-ed-grid-lg)" />

        <!-- Blueprint trace image overlay -->
        {#if blueprintUrl}
          <image
            href={blueprintUrl}
            x={blueprintOffset[0]}
            y={blueprintOffset[1]}
            width={blueprintNatSize.w * blueprintScale}
            height={blueprintNatSize.h * blueprintScale}
            opacity={blueprintOpacity}
            pointer-events="none"
          />
        {/if}

        <!-- Site boundary or building/level footprint -->
        {#if activeBuilding}
          {@const curLvlFp = effectiveLevelFootprint(activeLevel, activeBuilding) ?? activeBuilding.footprint}
          {#if activeLevel?.footprint && activeLevel.footprint.length >= 3}
            <polygon
              points={polygonPointsAttr(activeBuilding.footprint)}
              fill="url(#fp-ed-roof-hatch)"
              fill-opacity="0.72"
              stroke="#97abb3"
              stroke-width="0.06"
              stroke-dasharray="0.22 0.14"
            />
          {/if}
          <polygon
            points={polygonPointsAttr(curLvlFp)}
            fill="#ffffff"
            stroke="#9fb4bc"
            stroke-width="0.06"
          />
        {:else}
          <rect
            x="0"
            y="0"
            width={draft.site.width_m}
            height={draft.site.height_m}
            fill="#f2f6ee"
            stroke="#9ab094"
            stroke-width="0.08"
            stroke-dasharray="0.3 0.2"
          />
        {/if}

        <!-- Zones (parents first, then nested/overlapping) -->
        {#each [...levelZones.filter(z => !z.parent_id), ...levelZones.filter(z => Boolean(z.parent_id))] as zone (zone.id)}
          {@const st = ZONE_STYLES[zone.kind] ?? ZONE_STYLES.custom}
          {@const isSel = selection?.type === 'zone' && selection.id === zone.id}
          {@const c = polygonCentroid(zone.polygon)}
          <g
            class="fp-selectable"
            role="button"
            tabindex="0"
            aria-label={`Select zone ${zone.name}`}
            onpointerdown={e => {
              if (tool !== 'select' || e.button !== 0 || e.altKey) return;
              e.stopPropagation();
              selection = { type: 'zone', id: zone.id };
              const pt = clientToWorld(e.clientX, e.clientY);
              dragState = {
                kind: 'zone_body',
                id: zone.id,
                startWorld: pt,
                origPoly: zone.polygon.map(p => [...p]),
                moved: false,
              };
            }}
            onkeydown={e => { if (e.key === 'Enter' && tool === 'select') selection = { type: 'zone', id: zone.id }; }}
          >
            <polygon
              points={polygonPointsAttr(zone.polygon)}
              fill={zone.color || st.fill}
              fill-opacity={zone.kind === 'custom' ? 0.24 : zone.parent_id ? 0.58 : 0.86}
              stroke={isSel ? '#20635c' : st.stroke}
              stroke-width={isSel ? 0.1 : 0.045}
              stroke-dasharray={zone.parent_id || st.dash ? (st.dash ?? '0.14 0.1') : undefined}
            />
            <text x={c[0]} y={c[1]} text-anchor="middle" dominant-baseline="middle" font-size={zone.parent_id ? '0.26' : '0.35'} font-weight="600" fill={st.label} pointer-events="none">
              {zone.name}
            </text>
            <text x={c[0]} y={c[1] + 0.34} text-anchor="middle" font-size="0.21" fill={st.label} opacity="0.72" pointer-events="none">
              {polygonAreaM2(zone.polygon).toFixed(1)} m²
            </text>
          </g>
        {/each}

        <!-- Buildings on Outdoor level (rendered above outdoor lawn so clicking selects them cleanly) -->
        {#if !activeBuilding}
          {#each draft.buildings as bld (bld.id)}
            {@const c = polygonCentroid(bld.footprint)}
            {@const isSel = selection?.type === 'building' && selection.id === bld.id}
            <g
              transform={`translate(${bld.origin_m[0]}, ${bld.origin_m[1]}) rotate(${bld.rotation_deg})`}
              class="fp-selectable"
              role="button"
              tabindex="0"
              aria-label={`Select building ${bld.name}`}
              onpointerdown={e => {
                if (tool !== 'select' || e.button !== 0 || e.altKey) return;
                e.stopPropagation();
                selection = { type: 'building', id: bld.id };
                const pt = clientToWorld(e.clientX, e.clientY);
                dragState = {
                  kind: 'building_body',
                  id: bld.id,
                  offsetX: pt[0] - bld.origin_m[0],
                  offsetY: pt[1] - bld.origin_m[1],
                  moved: false,
                };
              }}
              onkeydown={e => { if (e.key === 'Enter' && tool === 'select') selection = { type: 'building', id: bld.id }; }}
            >
              <polygon
                points={polygonPointsAttr(bld.footprint)}
                fill="#ffffff"
                fill-opacity="0.92"
                stroke={isSel ? '#20635c' : '#536c75'}
                stroke-width={isSel ? '0.16' : '0.09'}
              />
              <text x={c[0]} y={c[1]} text-anchor="middle" dominant-baseline="middle" font-size="0.65" font-weight="700" fill="#274049" pointer-events="none">{bld.name}</text>
            </g>
          {/each}
        {/if}

        <!-- Fixtures -->
        {#each levelFixtures as fix (fix.id)}
          {@const isSel = selection?.type === 'fixture' && selection.id === fix.id}
          {@const cx = fix.x_m + fix.width_m / 2}
          {@const cy = fix.y_m + fix.height_m / 2}
          <g
            transform={fix.rotation_deg ? `rotate(${fix.rotation_deg} ${cx} ${cy})` : undefined}
            class="fp-selectable"
            role="button"
            tabindex="0"
            aria-label={`Select fixture ${fix.label || fix.kind}`}
            onpointerdown={e => {
              if (tool !== 'select' || e.button !== 0 || e.altKey) return;
              e.stopPropagation();
              selection = { type: 'fixture', id: fix.id };
              const pt = clientToWorld(e.clientX, e.clientY);
              dragState = { kind: 'fixture', id: fix.id, offsetX: pt[0] - fix.x_m, offsetY: pt[1] - fix.y_m, moved: false };
            }}
          >
            {#if fix.kind === 'tree'}
              <circle cx={cx} cy={cy} r={Math.min(fix.width_m, fix.height_m) / 2} fill="#c5dbb7" fill-opacity="0.75" stroke={isSel ? '#20635c' : '#7da16b'} stroke-width={isSel ? 0.09 : 0.05} />
              <circle cx={cx} cy={cy} r={Math.min(fix.width_m, fix.height_m) * 0.08} fill="#6d5640" />
            {:else}
              <rect
                x={fix.x_m}
                y={fix.y_m}
                width={fix.width_m}
                height={fix.height_m}
                rx="0.06"
                fill={fix.kind === 'rack' || fix.kind === 'panel' ? '#d4e4e8' : '#e6ddd0'}
                stroke={isSel ? '#20635c' : (fix.kind === 'rack' || fix.kind === 'panel' ? '#4d7c8a' : '#a99a84')}
                stroke-width={isSel ? 0.09 : 0.045}
              />
              {#if fix.kind === 'stairs'}
                {#each Array.from({ length: Math.max(3, Math.round(fix.height_m / 0.3) - 1) }, (_, i) => i + 1) as step}
                  {@const y = fix.y_m + (fix.height_m * step) / Math.max(4, Math.round(fix.height_m / 0.3))}
                  <line x1={fix.x_m} y1={y} x2={fix.x_m + fix.width_m} y2={y} stroke="#8f9fa5" stroke-width="0.03" />
                {/each}
              {/if}
              {#if fix.label}
                <text x={cx} y={cy} text-anchor="middle" dominant-baseline="middle" font-size="0.24" fill="#32464e" pointer-events="none">{fix.label}</text>
              {/if}
            {/if}
          </g>
        {/each}

        <!-- Walls + Openings -->
        {#each levelWalls as wall (wall.id)}
          {@const geom = decomposeWall(wall)}
          {@const isSel = selection?.type === 'wall' && selection.id === wall.id}
          {@const isHover = hoveredWallId === wall.id}
          {@const stroke = isSel ? '#20635c' : isHover ? '#2a8795' : wallColor(wall.kind)}
          {@const len = distanceM(wall.a, wall.b)}
          <g
            class="fp-selectable"
            role="button"
            tabindex="0"
            aria-label={`Select wall ${wall.id}`}
            onpointerdown={e => {
              if (tool !== 'select' || e.button !== 0 || e.altKey) return;
              e.stopPropagation();
              selection = { type: 'wall', id: wall.id };
              const pt = clientToWorld(e.clientX, e.clientY);
              dragState = {
                kind: 'wall_body',
                id: wall.id,
                startWorld: pt,
                origA: [...wall.a],
                origB: [...wall.b],
                moved: false,
              };
            }}
            onkeydown={e => { if (e.key === 'Enter' && tool === 'select') selection = { type: 'wall', id: wall.id }; }}
          >
            <!-- Wide invisible hit target for easy selection -->
            <line x1={wall.a[0]} y1={wall.a[1]} x2={wall.b[0]} y2={wall.b[1]} stroke="transparent" stroke-width={Math.max(0.46, wall.thickness_m + 0.24)} />
            {#each geom.segments as seg}
              <line
                x1={seg.a[0]} y1={seg.a[1]} x2={seg.b[0]} y2={seg.b[1]}
                {stroke}
                stroke-width={wall.thickness_m}
                stroke-linecap="square"
                stroke-dasharray={wall.kind === 'fence' ? '0.24 0.14' : undefined}
              />
            {/each}
            {#each geom.openings as op (op.opening.id)}
              {#if op.opening.kind === 'window'}
                <line x1={op.p1[0]} y1={op.p1[1]} x2={op.p2[0]} y2={op.p2[1]} stroke="#ffffff" stroke-width={op.thickness * 0.92} />
                <line x1={op.p1[0]} y1={op.p1[1]} x2={op.p2[0]} y2={op.p2[1]} stroke="#5e96a8" stroke-width={Math.max(0.04, op.thickness * 0.26)} />
              {:else if op.opening.kind === 'door' && op.doorArcPath && op.doorLeafEnd}
                {@const hinge = op.opening.swing.endsWith('right') ? op.p2 : op.p1}
                <path d={op.doorArcPath} fill="none" stroke="#8aa0a8" stroke-width="0.035" stroke-dasharray="0.09 0.07" />
                <line x1={hinge[0]} y1={hinge[1]} x2={op.doorLeafEnd[0]} y2={op.doorLeafEnd[1]} stroke="#56493c" stroke-width="0.065" stroke-linecap="round" />
              {:else}
                <line x1={op.p1[0]} y1={op.p1[1]} x2={op.p2[0]} y2={op.p2[1]} stroke="#9cb0b6" stroke-width="0.05" stroke-dasharray="0.12 0.1" />
              {/if}
            {/each}
            {#if len >= 0.6}
              {@const mx = (wall.a[0] + wall.b[0]) / 2}
              {@const my = (wall.a[1] + wall.b[1]) / 2}
              {@const ux = (wall.b[0] - wall.a[0]) / len}
              {@const uy = (wall.b[1] - wall.a[1]) / len}
              <text
                x={mx - uy * 0.36}
                y={my + ux * 0.36}
                text-anchor="middle"
                dominant-baseline="middle"
                font-size="0.24"
                font-weight={isSel ? '700' : '500'}
                font-family="ui-monospace, monospace"
                fill={isSel ? '#184e49' : '#5e7680'}
                paint-order="stroke"
                stroke="#fafaf6"
                stroke-width="0.09"
                pointer-events="none"
              >
                {formatLengthM(len)}
              </text>
            {/if}
          </g>
        {/each}

        <!-- Selected Wall Endpoint Handles (rendered on top of all walls) -->
        {#if selectedWall && selectedWall.level_id === activeLevelId}
          <circle
            cx={selectedWall.a[0]} cy={selectedWall.a[1]} r="0.18"
            fill="#ffffff" stroke="#20635c" stroke-width="0.07"
            class="fp-handle"
            role="button"
            tabindex="0"
            aria-label="Drag wall start endpoint"
            onpointerdown={e => { e.stopPropagation(); dragState = { kind: 'wall_end', id: selectedWall.id, end: 'a', moved: false }; }}
          />
          <circle
            cx={selectedWall.b[0]} cy={selectedWall.b[1]} r="0.18"
            fill="#ffffff" stroke="#20635c" stroke-width="0.07"
            class="fp-handle"
            role="button"
            tabindex="0"
            aria-label="Drag wall end endpoint"
            onpointerdown={e => { e.stopPropagation(); dragState = { kind: 'wall_end', id: selectedWall.id, end: 'b', moved: false }; }}
          />
        {/if}

        <!-- Selected Zone Vertex & Edge-Midpoint Handles (rendered on top of everything) -->
        {#if selectedZone && selectedZone.level_id === activeLevelId}
          {#each selectedZone.polygon as pt, idx (idx)}
            {@const nextPt = selectedZone.polygon[(idx + 1) % selectedZone.polygon.length]}
            {@const midX = (pt[0] + nextPt[0]) / 2}
            {@const midY = (pt[1] + nextPt[1]) / 2}
            <!-- Clickable midpoint (+) to add a new corner on this edge -->
            <g
              class="fp-mid-handle"
              role="button"
              tabindex="0"
              aria-label={`Insert zone corner on edge ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) insertZoneCorner(selectedZone, idx); }}
            >
              <circle cx={midX} cy={midY} r="0.13" fill="#e6f5f2" stroke="#20635c" stroke-width="0.04" />
              <line x1={midX - 0.06} y1={midY} x2={midX + 0.06} y2={midY} stroke="#20635c" stroke-width="0.035" />
              <line x1={midX} y1={midY - 0.06} x2={midX} y2={midY + 0.06} stroke="#20635c" stroke-width="0.035" />
            </g>
            <!-- Draggable corner handle (right-click to remove) -->
            <circle
              cx={pt[0]} cy={pt[1]} r="0.16"
              fill="#ffffff" stroke="#20635c" stroke-width="0.065"
              class="fp-handle"
              role="button"
              tabindex="0"
              aria-label={`Drag zone corner ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) dragState = { kind: 'zone_vertex', id: selectedZone.id, index: idx, moved: false }; }}
              oncontextmenu={e => { e.preventDefault(); e.stopPropagation(); removeZoneCorner(selectedZone, idx); }}
            />
          {/each}
        {/if}

        <!-- Selected Building Footprint Vertex & Edge-Midpoint Handles (works on Outdoor AND building levels!) -->
        {#if selectedBuilding && (!activeBuilding || activeBuilding.id === selectedBuilding.id)}
          {@const inLocal = Boolean(activeBuilding && activeBuilding.id === selectedBuilding.id)}
          {@const worldPts = inLocal ? selectedBuilding.footprint : selectedBuilding.footprint.map(p => localToSite(p, selectedBuilding))}
          <polygon
            points={polygonPointsAttr(worldPts)}
            fill="none"
            stroke="#20635c"
            stroke-width="0.1"
            stroke-dasharray="0.22 0.12"
            pointer-events="none"
          />
          {#each worldPts as pt, idx (idx)}
            {@const nextPt = worldPts[(idx + 1) % worldPts.length]}
            {@const midX = (pt[0] + nextPt[0]) / 2}
            {@const midY = (pt[1] + nextPt[1]) / 2}
            <g
              class="fp-mid-handle"
              role="button"
              tabindex="0"
              aria-label={`Insert building corner on edge ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) insertBuildingCorner(selectedBuilding, idx, inLocal); }}
            >
              <circle cx={midX} cy={midY} r={inLocal ? 0.14 : 0.22} fill="#e6f5f2" stroke="#20635c" stroke-width={inLocal ? 0.045 : 0.06} />
              <line x1={midX - (inLocal ? 0.065 : 0.1)} y1={midY} x2={midX + (inLocal ? 0.065 : 0.1)} y2={midY} stroke="#20635c" stroke-width={inLocal ? 0.038 : 0.055} />
              <line x1={midX} y1={midY - (inLocal ? 0.065 : 0.1)} x2={midX} y2={midY + (inLocal ? 0.065 : 0.1)} stroke="#20635c" stroke-width={inLocal ? 0.038 : 0.055} />
            </g>
            <circle
              cx={pt[0]} cy={pt[1]} r={inLocal ? 0.18 : 0.26}
              fill="#ffffff" stroke="#20635c" stroke-width={inLocal ? 0.07 : 0.09}
              class="fp-handle"
              role="button"
              tabindex="0"
              aria-label={`Drag building corner ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) dragState = { kind: 'building_vertex', id: selectedBuilding.id, index: idx, inLocalFrame: inLocal, moved: false }; }}
              oncontextmenu={e => { e.preventDefault(); e.stopPropagation(); removeBuildingCorner(selectedBuilding, idx); }}
            />
          {/each}
        {/if}

        <!-- Selected Level Custom Footprint Vertex & Edge-Midpoint Handles -->
        {#if selectedLevelFootprint && selectedLevelFootprint.id === activeLevelId && selectedLevelFootprint.footprint}
          {@const lvlPts = selectedLevelFootprint.footprint}
          <polygon
            points={polygonPointsAttr(lvlPts)}
            fill="none"
            stroke="#20635c"
            stroke-width="0.1"
            stroke-dasharray="0.22 0.12"
            pointer-events="none"
          />
          {#each lvlPts as pt, idx (idx)}
            {@const nextPt = lvlPts[(idx + 1) % lvlPts.length]}
            {@const midX = (pt[0] + nextPt[0]) / 2}
            {@const midY = (pt[1] + nextPt[1]) / 2}
            <g
              class="fp-mid-handle"
              role="button"
              tabindex="0"
              aria-label={`Insert floor corner on edge ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) insertLevelCorner(selectedLevelFootprint, idx, true); }}
            >
              <circle cx={midX} cy={midY} r="0.14" fill="#e6f5f2" stroke="#20635c" stroke-width="0.045" />
              <line x1={midX - 0.065} y1={midY} x2={midX + 0.065} y2={midY} stroke="#20635c" stroke-width="0.038" />
              <line x1={midX} y1={midY - 0.065} x2={midX} y2={midY + 0.065} stroke="#20635c" stroke-width="0.038" />
            </g>
            <circle
              cx={pt[0]} cy={pt[1]} r="0.18"
              fill="#ffffff" stroke="#20635c" stroke-width="0.07"
              class="fp-handle"
              role="button"
              tabindex="0"
              aria-label={`Drag floor corner ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) dragState = { kind: 'level_vertex', id: selectedLevelFootprint.id, index: idx, moved: false }; }}
              oncontextmenu={e => { e.preventDefault(); e.stopPropagation(); removeLevelCorner(selectedLevelFootprint, idx); }}
            />
          {/each}
        {/if}

        <!-- Live drawing previews -->
        {#if tool === 'wall' && wallStart && cursorM}
          {@const previewLen = distanceM(wallStart, cursorM)}
          <line x1={wallStart[0]} y1={wallStart[1]} x2={cursorM[0]} y2={cursorM[1]} stroke="#20635c" stroke-width="0.16" stroke-dasharray="0.18 0.1" pointer-events="none" />
          <text
            x={(wallStart[0] + cursorM[0]) / 2}
            y={(wallStart[1] + cursorM[1]) / 2 - 0.3}
            text-anchor="middle"
            font-size="0.32"
            font-weight="700"
            font-family="ui-monospace, monospace"
            fill="#19524c"
            pointer-events="none"
          >
            {formatLengthM(previewLen)}
          </text>
        {/if}

        {#if tool === 'zone_rect' && rectStart && cursorM}
          {@const x = Math.min(rectStart[0], cursorM[0])}
          {@const y = Math.min(rectStart[1], cursorM[1])}
          {@const w = Math.abs(cursorM[0] - rectStart[0])}
          {@const h = Math.abs(cursorM[1] - rectStart[1])}
          <rect {x} {y} width={w} height={h} fill="#20635c" fill-opacity="0.14" stroke="#20635c" stroke-width="0.06" stroke-dasharray="0.14 0.1" pointer-events="none" />
          <text x={x + w / 2} y={y + h / 2} text-anchor="middle" dominant-baseline="middle" font-size="0.32" font-weight="700" fill="#184e49" pointer-events="none">
            {w.toFixed(2)} × {h.toFixed(2)} m ({(w * h).toFixed(1)} m²)
          </text>
        {/if}

        {#if tool === 'zone_poly' && polyPoints.length > 0}
          <polyline
            points={polygonPointsAttr(cursorM ? [...polyPoints, cursorM] : polyPoints)}
            fill="none"
            stroke="#20635c"
            stroke-width="0.07"
            stroke-dasharray="0.15 0.08"
            pointer-events="none"
          />
          {#each polyPoints as pt, i}
            <circle cx={pt[0]} cy={pt[1]} r={i === 0 ? 0.18 : 0.11} fill={i === 0 ? '#20635c' : '#ffffff'} stroke="#20635c" stroke-width="0.05" pointer-events="none" />
          {/each}
        {/if}

        {#if hoveredOpeningPos}
          <circle cx={hoveredOpeningPos.pt[0]} cy={hoveredOpeningPos.pt[1]} r="0.18" fill="#2a8795" fill-opacity="0.35" stroke="#2a8795" stroke-width="0.06" pointer-events="none" />
        {/if}

        {#if tool === 'calibrate' && calPoints.length > 0}
          {#each calPoints as cp}
            <circle cx={cp[0]} cy={cp[1]} r="0.16" fill="#c45d3a" stroke="#fff" stroke-width="0.05" />
          {/each}
          {#if calPoints.length === 2}
            <line x1={calPoints[0][0]} y1={calPoints[0][1]} x2={calPoints[1][0]} y2={calPoints[1][1]} stroke="#c45d3a" stroke-width="0.06" />
          {/if}
        {/if}

        {#if cursorM && tool !== 'select'}
          <circle cx={cursorM[0]} cy={cursorM[1]} r="0.09" fill="#20635c" pointer-events="none" />
        {/if}

        <!-- Origin (0,0) reference axes & live X/Y crosshair + viewport rulers -->
        <g pointer-events="none">
          <!-- Subtle origin axes (x=0, y=0) -->
          <line x1={0} y1={view.y} x2={0} y2={view.y + view.h} stroke="#20635c" stroke-opacity="0.22" stroke-width={rulerGuide.bar * 0.045} stroke-dasharray={`${rulerGuide.bar * 0.25} ${rulerGuide.bar * 0.18}`} />
          <line x1={view.x} y1={0} x2={view.x + view.w} y2={0} stroke="#20635c" stroke-opacity="0.22" stroke-width={rulerGuide.bar * 0.045} stroke-dasharray={`${rulerGuide.bar * 0.25} ${rulerGuide.bar * 0.18}`} />

          <!-- Live cursor X/Y crosshair lines -->
          {#if cursorM}
            <line x1={cursorM[0]} y1={view.y + rulerGuide.bar} x2={cursorM[0]} y2={view.y + view.h} stroke="#20635c" stroke-opacity="0.32" stroke-width={rulerGuide.bar * 0.04} stroke-dasharray={`${rulerGuide.bar * 0.2} ${rulerGuide.bar * 0.15}`} />
            <line x1={view.x + rulerGuide.bar} y1={cursorM[1]} x2={view.x + view.w} y2={cursorM[1]} stroke="#20635c" stroke-opacity="0.32" stroke-width={rulerGuide.bar * 0.04} stroke-dasharray={`${rulerGuide.bar * 0.2} ${rulerGuide.bar * 0.15}`} />
          {/if}

          <!-- Top X-axis metric ruler -->
          <rect x={view.x} y={view.y} width={view.w} height={rulerGuide.bar} fill="#f4f6f4" fill-opacity="0.94" />
          <line x1={view.x} y1={view.y + rulerGuide.bar} x2={view.x + view.w} y2={view.y + rulerGuide.bar} stroke="#c8d5d8" stroke-width={rulerGuide.bar * 0.04} />
          {#each rulerGuide.xTicks as tx (tx)}
            {#if tx >= view.x + rulerGuide.bar * 1.1 && tx <= view.x + view.w}
              <line x1={tx} y1={view.y + rulerGuide.bar * 0.62} x2={tx} y2={view.y + rulerGuide.bar} stroke={tx === 0 ? '#20635c' : '#83979f'} stroke-width={rulerGuide.bar * (tx === 0 ? 0.06 : 0.035)} />
              <text x={tx + rulerGuide.bar * 0.1} y={view.y + rulerGuide.bar * 0.48} font-size={rulerGuide.font} font-weight={tx === 0 ? '700' : '500'} font-family="ui-monospace, monospace" fill={tx === 0 ? '#20635c' : '#536972'}>
                {tx}
              </text>
            {/if}
          {/each}

          <!-- Left Y-axis metric ruler -->
          <rect x={view.x} y={view.y + rulerGuide.bar} width={rulerGuide.bar} height={view.h - rulerGuide.bar} fill="#f4f6f4" fill-opacity="0.94" />
          <line x1={view.x + rulerGuide.bar} y1={view.y} x2={view.x + rulerGuide.bar} y2={view.y + view.h} stroke="#c8d5d8" stroke-width={rulerGuide.bar * 0.04} />
          {#each rulerGuide.yTicks as ty (ty)}
            {#if ty >= view.y + rulerGuide.bar * 1.1 && ty <= view.y + view.h}
              <line x1={view.x + rulerGuide.bar * 0.62} y1={ty} x2={view.x + rulerGuide.bar} y2={ty} stroke={ty === 0 ? '#20635c' : '#83979f'} stroke-width={rulerGuide.bar * (ty === 0 ? 0.06 : 0.035)} />
              <text
                x={view.x + rulerGuide.bar * 0.45}
                y={ty - rulerGuide.bar * 0.1}
                text-anchor="end"
                font-size={rulerGuide.font}
                font-weight={ty === 0 ? '700' : '500'}
                font-family="ui-monospace, monospace"
                fill={ty === 0 ? '#20635c' : '#536972'}
                transform={`rotate(-90 ${(view.x + rulerGuide.bar * 0.45).toFixed(3)} ${(ty - rulerGuide.bar * 0.1).toFixed(3)})`}
              >
                {ty}
              </text>
            {/if}
          {/each}

          <!-- Live cursor coordinate badges on X & Y rulers -->
          {#if cursorM}
            <g>
              <rect x={cursorM[0] - rulerGuide.bar * 0.9} y={view.y + rulerGuide.bar * 0.08} width={rulerGuide.bar * 1.8} height={rulerGuide.bar * 0.84} rx={rulerGuide.bar * 0.18} fill="#20635c" />
              <text x={cursorM[0]} y={view.y + rulerGuide.bar * 0.52} text-anchor="middle" dominant-baseline="middle" font-size={rulerGuide.font * 0.92} font-weight="700" font-family="ui-monospace, monospace" fill="#ffffff">
                {cursorM[0].toFixed(1)}
              </text>
              <rect x={view.x + rulerGuide.bar * 0.08} y={cursorM[1] - rulerGuide.bar * 0.42} width={rulerGuide.bar * 0.84} height={rulerGuide.bar * 0.84} rx={rulerGuide.bar * 0.16} fill="#20635c" />
              <text x={view.x + rulerGuide.bar * 0.5} y={cursorM[1] + rulerGuide.bar * 0.02} text-anchor="middle" dominant-baseline="middle" font-size={rulerGuide.font * 0.78} font-weight="700" font-family="ui-monospace, monospace" fill="#ffffff">
                {cursorM[1].toFixed(1)}
              </text>
            </g>
          {/if}

          <!-- Corner X/Y axis label box -->
          <rect x={view.x} y={view.y} width={rulerGuide.bar} height={rulerGuide.bar} fill="#e6eeed" stroke="#c8d5d8" stroke-width={rulerGuide.bar * 0.04} />
          <text x={view.x + rulerGuide.bar * 0.5} y={view.y + rulerGuide.bar * 0.54} text-anchor="middle" dominant-baseline="middle" font-size={rulerGuide.font * 0.78} font-weight="700" font-family="ui-monospace, monospace" fill="#20635c">
            X/Y
          </text>
        </g>
      </svg>

      <div class="fp-canvas-hud-bl">
        {#if cursorM}
          <span class="mono">X {cursorM[0].toFixed(2)} m · Y {cursorM[1].toFixed(2)} m</span>
        {/if}
        <span class="muted">· Wheel to zoom · Drag background to pan</span>
      </div>
    </div>

    <!-- Right Inspector Panel -->
    <aside class="fp-inspector">
      {#if selectedWall}
        {@const wLen = distanceM(selectedWall.a, selectedWall.b)}
        <div class="fp-insp-head">
          <h4>Wall</h4>
          <button type="button" class="danger fp-btn-xs" onclick={deleteSelected}>Delete wall</button>
        </div>
        <label>
          Exact length (m)
          <input
            type="number"
            step="0.05"
            min="0.1"
            value={roundM(wLen, 0.01)}
            onchange={e => updateWallLength(selectedWall, e.currentTarget.value)}
          />
        </label>
        <div class="fp-grid-2">
          <label>Start X (m)
            <input type="number" step="0.05" value={roundM(selectedWall.a[0], 0.01)} onchange={e => {
              const v = Number(e.currentTarget.value);
              if (Number.isFinite(v)) { pushUndo(); selectedWall.a = [v, selectedWall.a[1]]; draft.walls = [...draft.walls]; }
            }} />
          </label>
          <label>Start Y (m)
            <input type="number" step="0.05" value={roundM(selectedWall.a[1], 0.01)} onchange={e => {
              const v = Number(e.currentTarget.value);
              if (Number.isFinite(v)) { pushUndo(); selectedWall.a = [selectedWall.a[0], v]; draft.walls = [...draft.walls]; }
            }} />
          </label>
          <label>End X (m)
            <input type="number" step="0.05" value={roundM(selectedWall.b[0], 0.01)} onchange={e => {
              const v = Number(e.currentTarget.value);
              if (Number.isFinite(v)) { pushUndo(); selectedWall.b = [v, selectedWall.b[1]]; draft.walls = [...draft.walls]; }
            }} />
          </label>
          <label>End Y (m)
            <input type="number" step="0.05" value={roundM(selectedWall.b[1], 0.01)} onchange={e => {
              const v = Number(e.currentTarget.value);
              if (Number.isFinite(v)) { pushUndo(); selectedWall.b = [selectedWall.b[0], v]; draft.walls = [...draft.walls]; }
            }} />
          </label>
        </div>
        <div class="fp-grid-2">
          <label>
            Thickness (m)
            <input type="number" step="0.02" min="0.04" max="1" bind:value={selectedWall.thickness_m} oninput={() => { draft.walls = [...draft.walls]; dirty = true; }} />
          </label>
          <label>
            Kind
            <select bind:value={selectedWall.kind} onchange={() => { draft.walls = [...draft.walls]; dirty = true; }}>
              <option value="exterior">Exterior</option>
              <option value="interior">Interior</option>
              <option value="fence">Fence</option>
              <option value="retaining">Retaining</option>
            </select>
          </label>
        </div>

        <div class="fp-insp-subhead">
          <h5>Openings ({selectedWall.openings.length})</h5>
          <div class="fp-inline-row">
            <button type="button" class="light fp-btn-xs" onclick={() => addOpeningToWall(selectedWall, 'door')}>+ Door</button>
            <button type="button" class="light fp-btn-xs" onclick={() => addOpeningToWall(selectedWall, 'window')}>+ Win</button>
            <button type="button" class="light fp-btn-xs" onclick={() => addOpeningToWall(selectedWall, 'passage')}>+ Open</button>
          </div>
        </div>
        {#each selectedWall.openings as op, idx (op.id)}
          <div class="fp-opening-row">
            <div class="fp-opening-row-head">
              <strong>{op.kind}</strong>
              <button type="button" class="text-button danger-link" onclick={() => {
                pushUndo();
                selectedWall.openings = selectedWall.openings.filter((_, i) => i !== idx);
                draft.walls = [...draft.walls];
              }}>Remove</button>
            </div>
            <div class="fp-grid-2">
              <label>Offset (m)
                <input type="number" step="0.05" min="0" bind:value={op.offset_m} oninput={() => { draft.walls = [...draft.walls]; dirty = true; }} />
              </label>
              <label>Width (m)
                <input type="number" step="0.05" min="0.3" bind:value={op.width_m} oninput={() => { draft.walls = [...draft.walls]; dirty = true; }} />
              </label>
            </div>
            {#if op.kind === 'door'}
              <label>Swing
                <select bind:value={op.swing} onchange={() => { draft.walls = [...draft.walls]; dirty = true; }}>
                  {#each SWINGS as sw}<option value={sw}>{sw}</option>{/each}
                </select>
              </label>
            {/if}
          </div>
        {:else}
          <p class="muted fp-hint">Click + Door / + Win above, or pick an opening tool and click the wall.</p>
        {/each}

      {:else if selectedZone}
        {@const resolved = resolvedPaths.get(selectedZone.id)}
        {@const zb = zoneBounds(selectedZone)}
        <div class="fp-insp-head">
          <h4>Zone</h4>
          <button type="button" class="danger fp-btn-xs" onclick={deleteSelected}>Delete zone</button>
        </div>
        <div class="fp-path-preview mono">{resolved?.dotted ?? selectedZone.slug}</div>
        <label>
          Display name
          <input type="text" bind:value={selectedZone.name} oninput={() => { draft.zones = [...draft.zones]; dirty = true; }} />
        </label>
        <label>
          Location slug (unique in sibling level)
          <div class="fp-inline-row">
            <input type="text" class="mono" bind:value={selectedZone.slug} oninput={() => { draft.zones = [...draft.zones]; dirty = true; }} />
            <button type="button" class="light fp-btn-sm" onclick={() => { selectedZone.slug = slugifySegment(selectedZone.name); draft.zones = [...draft.zones]; dirty = true; }}>Auto</button>
          </div>
        </label>
        <label>
          Parent zone (nest or leave None for overlapping)
          <select value={selectedZone.parent_id ?? ''} onchange={e => {
            pushUndo();
            selectedZone.parent_id = e.currentTarget.value || null;
            draft.zones = [...draft.zones];
          }}>
            <option value="">None (direct under level prefix)</option>
            {#each levelZones.filter(z => z.id !== selectedZone.id) as other (other.id)}
              <option value={other.id}>{other.name} ({resolvedPaths.get(other.id)?.dotted ?? other.slug})</option>
            {/each}
          </select>
        </label>
        <label>
          Kind
          <select bind:value={selectedZone.kind} onchange={() => { draft.zones = [...draft.zones]; dirty = true; }}>
            {#each ZONE_KINDS as zk}<option value={zk}>{zk}</option>{/each}
          </select>
        </label>
        {#if isAxisAlignedRect(selectedZone.polygon)}
          <div class="fp-grid-2">
            <label>Width (m)
              <input type="number" step="0.1" min="0.2" value={zb.width} onchange={e => resizeRectZone(selectedZone, Number(e.currentTarget.value), zb.height)} />
            </label>
            <label>Depth (m)
              <input type="number" step="0.1" min="0.2" value={zb.height} onchange={e => resizeRectZone(selectedZone, zb.width, Number(e.currentTarget.value))} />
            </label>
          </div>
        {/if}
        <div class="fp-inline-row">
          <button type="button" class="light fp-btn-xs" onclick={() => splitLongestZoneEdge(selectedZone)}>+ Add corner</button>
          {#if selectedZone.polygon.length > 3}
            <button type="button" class="light fp-btn-xs" onclick={() => {
              pushUndo();
              selectedZone.polygon = selectedZone.polygon.slice(0, -1);
              draft.zones = [...draft.zones];
            }}>Remove corner</button>
          {/if}
        </div>
        <p class="muted fp-hint">Drag corners on canvas to reshape · Area: <strong>{polygonAreaM2(selectedZone.polygon).toFixed(2)} m²</strong></p>

      {:else if selectedFixture}
        <div class="fp-insp-head">
          <h4>Fixture</h4>
          <button type="button" class="danger fp-btn-xs" onclick={deleteSelected}>Delete fixture</button>
        </div>
        <label>Label
          <input type="text" bind:value={selectedFixture.label} oninput={() => { draft.fixtures = [...draft.fixtures]; dirty = true; }} />
        </label>
        <label>Kind
          <select bind:value={selectedFixture.kind} onchange={() => { draft.fixtures = [...draft.fixtures]; dirty = true; }}>
            {#each FIXTURE_KINDS as fk}<option value={fk}>{fk}</option>{/each}
          </select>
        </label>
        <div class="fp-grid-2">
          <label>X (m)<input type="number" step="0.1" bind:value={selectedFixture.x_m} oninput={() => { draft.fixtures = [...draft.fixtures]; dirty = true; }} /></label>
          <label>Y (m)<input type="number" step="0.1" bind:value={selectedFixture.y_m} oninput={() => { draft.fixtures = [...draft.fixtures]; dirty = true; }} /></label>
          <label>Width (m)<input type="number" step="0.1" min="0.1" bind:value={selectedFixture.width_m} oninput={() => { draft.fixtures = [...draft.fixtures]; dirty = true; }} /></label>
          <label>Height (m)<input type="number" step="0.1" min="0.1" bind:value={selectedFixture.height_m} oninput={() => { draft.fixtures = [...draft.fixtures]; dirty = true; }} /></label>
        </div>
        <label>Rotation (°)
          <input type="number" step="15" bind:value={selectedFixture.rotation_deg} oninput={() => { draft.fixtures = [...draft.fixtures]; dirty = true; }} />
        </label>
        {#if selectedFixture.kind === 'stairs'}
          <label>Connects to level
            <select value={selectedFixture.connects_level_id ?? ''} onchange={e => {
              selectedFixture.connects_level_id = e.currentTarget.value || null;
              draft.fixtures = [...draft.fixtures];
              dirty = true;
            }}>
              <option value="">None</option>
              {#each draft.levels.filter(l => l.id !== activeLevelId) as lvl (lvl.id)}
                <option value={lvl.id}>{lvl.name}</option>
              {/each}
            </select>
          </label>
        {/if}

      {:else if selectedBuilding}
        {@const bb = buildingBounds(selectedBuilding)}
        <div class="fp-insp-head">
          <h4>Building · {selectedBuilding.name}</h4>
          <button type="button" class="danger fp-btn-xs" onclick={() => deleteBuilding(selectedBuilding.id)}>Delete</button>
        </div>
        <label>Name
          <input type="text" bind:value={selectedBuilding.name} oninput={() => { draft.buildings = [...draft.buildings]; dirty = true; }} />
        </label>
        <div class="fp-grid-2">
          <label>Site X (m)
            <input type="number" step="0.5" bind:value={selectedBuilding.origin_m[0]} oninput={() => { draft.buildings = [...draft.buildings]; dirty = true; }} />
          </label>
          <label>Site Y (m)
            <input type="number" step="0.5" bind:value={selectedBuilding.origin_m[1]} oninput={() => { draft.buildings = [...draft.buildings]; dirty = true; }} />
          </label>
          {#if isAxisAlignedRect(selectedBuilding.footprint)}
            <label>Footprint W (m)
              <input type="number" step="0.5" min="1" value={roundM(bb.width, 0.05)} onchange={e => resizeBuildingFootprint(selectedBuilding, Number(e.currentTarget.value), bb.height)} />
            </label>
            <label>Footprint D (m)
              <input type="number" step="0.5" min="1" value={roundM(bb.height, 0.05)} onchange={e => resizeBuildingFootprint(selectedBuilding, bb.width, Number(e.currentTarget.value))} />
            </label>
          {/if}
        </div>
        <label>Rotation (°)
          <input type="number" step="5" bind:value={selectedBuilding.rotation_deg} oninput={() => { draft.buildings = [...draft.buildings]; dirty = true; }} />
        </label>

        <h5>Footprint shape ({selectedBuilding.footprint.length} corners · {polygonAreaM2(selectedBuilding.footprint).toFixed(1)} m²)</h5>
        <p class="muted fp-hint">
          Click any <strong>+</strong> dot on an edge to add a corner (for a vindfang or side wing), drag white circles to shape, right-click a corner to remove.
        </p>
        <div class="fp-inline-row">
          <button type="button" class="light fp-btn-xs" onclick={() => insertBuildingCorner(selectedBuilding, 0)}>+ Add corner</button>
          {#if selectedBuilding.footprint.length > 3}
            <button type="button" class="light fp-btn-xs" onclick={() => removeBuildingCorner(selectedBuilding, selectedBuilding.footprint.length - 1)}>Remove corner</button>
          {/if}
        </div>
        <div class="fp-tool-group">
          {#if activeLevel?.building_id === selectedBuilding.id}
            <button type="button" class="light fp-btn-sm" onclick={() => syncExteriorWallsToFootprint(selectedBuilding, true)}>
              Sync exterior walls on this floor
            </button>
          {/if}
          <button type="button" class="light fp-btn-sm" onclick={() => syncExteriorWallsToFootprint(selectedBuilding, false)}>
            Sync exterior walls on all floors
          </button>
        </div>
        <p class="muted fp-hint">Syncing replaces only exterior walls to match the footprint while keeping interior walls and zones.</p>

      {:else if selectedLevelFootprint && selectedLevelFootprint.footprint}
        {@const lb = polyBounds(selectedLevelFootprint.footprint)}
        {@const lvlBld = selectedLevelFootprint.building_id ? draft.buildings.find(b => b.id === selectedLevelFootprint.building_id) ?? null : null}
        <div class="fp-insp-head">
          <h4>Floor shape · {selectedLevelFootprint.name}</h4>
          <button type="button" class="text-button" onclick={() => { selection = null; }}>Done</button>
        </div>
        <p class="muted fp-hint">
          Custom slab for this floor only ({selectedLevelFootprint.footprint.length} corners · {polygonAreaM2(selectedLevelFootprint.footprint).toFixed(1)} m²).
          Lower building areas outside this slab render as a hatched roof.
        </p>
        <div class="fp-grid-2">
          <label>Left X (m)
            <input type="number" step="0.25" value={roundM(lb.minX, 0.05)} onchange={e => setLevelFootprintRect(selectedLevelFootprint, Number(e.currentTarget.value), lb.minY, lb.width, lb.height)} />
          </label>
          <label>Top Y (m)
            <input type="number" step="0.25" value={roundM(lb.minY, 0.05)} onchange={e => setLevelFootprintRect(selectedLevelFootprint, lb.minX, Number(e.currentTarget.value), lb.width, lb.height)} />
          </label>
          <label>Width (m)
            <input type="number" step="0.25" min="1" value={lb.width} onchange={e => setLevelFootprintRect(selectedLevelFootprint, lb.minX, lb.minY, Number(e.currentTarget.value), lb.height)} />
          </label>
          <label>Depth (m)
            <input type="number" step="0.25" min="1" value={lb.height} onchange={e => setLevelFootprintRect(selectedLevelFootprint, lb.minX, lb.minY, lb.width, Number(e.currentTarget.value))} />
          </label>
        </div>
        <p class="muted fp-hint">Tip: typing Width/Depth snaps to a clean rectangle; or drag any corner / click <strong>+</strong> midpoints for a custom polygon (right-click corner to remove).</p>
        <div class="fp-inline-row">
          <button type="button" class="light fp-btn-xs" onclick={() => insertLevelCorner(selectedLevelFootprint, 0)}>+ Add corner</button>
          {#if selectedLevelFootprint.footprint.length > 3}
            <button type="button" class="light fp-btn-xs" onclick={() => removeLevelCorner(selectedLevelFootprint, selectedLevelFootprint.footprint!.length - 1)}>Remove corner</button>
          {/if}
        </div>
        {#if lvlBld}
          <button type="button" class="light fp-btn-sm" onclick={() => syncExteriorWallsToFootprint(lvlBld, true)}>
            Sync exterior walls on this floor
          </button>
        {/if}
        <button type="button" class="text-button danger-link" onclick={() => resetLevelFootprint(selectedLevelFootprint)}>
          Reset to full building footprint
        </button>

      {:else}
        <div class="fp-insp-head">
          <h4>Active level</h4>
          {#if activeLevel && draft.levels.length > 1}
            <button type="button" class="danger fp-btn-xs" onclick={() => deleteLevel(activeLevel.id)}>Delete story</button>
          {/if}
        </div>
        {#if activeLevel}
          {#if activeBuilding}
            <div class="fp-tool-group">
              <button type="button" class="light fp-btn-sm" onclick={() => startCustomLevelFootprint(activeLevel, activeBuilding)}>
                {activeLevel.footprint
                  ? `Edit this floor's custom shape (${activeLevel.footprint.length} corners)`
                  : 'Customize this floor’s shape (smaller / different)'}
              </button>
              <button type="button" class="light fp-btn-sm" onclick={() => { selection = { type: 'building', id: activeBuilding.id }; }}>
                Edit {activeBuilding.name} footprint ({activeBuilding.footprint.length} corners)
              </button>
            </div>
          {/if}
          <label>Level name
            <input type="text" bind:value={activeLevel.name} oninput={() => { draft.levels = [...draft.levels]; dirty = true; }} />
          </label>
          {#if activeLevel.building_id}
            <label>Floor
              <select value={String(activeLevel.ordinal)} onchange={e => {
                pushUndo();
                activeLevel.ordinal = Number(e.currentTarget.value);
                draft.levels = [...draft.levels];
              }}>
                {#each FLOOR_OPTIONS as opt (opt.ordinal)}
                  <option value={String(opt.ordinal)}>{opt.label}</option>
                {/each}
              </select>
            </label>
            <p class="muted fp-hint">1st floor = ground level, 2nd floor = one above.</p>
          {/if}
          <label>Elevation (m)
            <input type="number" step="0.1" bind:value={activeLevel.elevation_m} oninput={() => { draft.levels = [...draft.levels]; dirty = true; }} />
          </label>
          <label>Path prefix (dot-separated)
            <input
              type="text"
              class="mono"
              value={activeLevel.path_prefix.join('.')}
              onchange={e => {
                pushUndo();
                activeLevel.path_prefix = e.currentTarget.value.split('.').map(s => slugifySegment(s)).filter(Boolean);
                draft.levels = [...draft.levels];
              }}
            />
          </label>
        {/if}

        <h5>Buildings ({draft.buildings.length})</h5>
        <div class="fp-struct-list">
          {#each draft.buildings as bld (bld.id)}
            <div class="fp-struct-row">
              <button type="button" class="text-button" onclick={() => { selection = { type: 'building', id: bld.id }; }}>
                {bld.name}
              </button>
              <button type="button" class="text-button danger-link" onclick={() => deleteBuilding(bld.id)}>Delete</button>
            </div>
          {:else}
            <p class="muted fp-hint">No buildings yet — click + Building above.</p>
          {/each}
        </div>

        <h5>Property lot</h5>
        <label>Plan name
          <input type="text" bind:value={draft.name} oninput={() => { dirty = true; }} />
        </label>
        <div class="fp-grid-3">
          <label>W (m)<input type="number" step="1" min="2" bind:value={draft.site.width_m} oninput={() => { dirty = true; }} /></label>
          <label>H (m)<input type="number" step="1" min="2" bind:value={draft.site.height_m} oninput={() => { dirty = true; }} /></label>
          <label>North °<input type="number" step="5" bind:value={draft.site.north_deg} oninput={() => { dirty = true; }} /></label>
        </div>

        {#if validationErrors.length > 0}
          <div class="fp-val-list">
            <h5>Validation issues</h5>
            <ul>
              {#each validationErrors as err}<li>{err}</li>{/each}
            </ul>
          </div>
        {/if}
      {/if}
    </aside>
  </div>
</section>
