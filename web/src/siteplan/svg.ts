/**
 * Architectural SVG styling, wall/opening geometry, and standalone SVG exporter.
 * Zero framework dependencies — shared by Svelte 5 and SolidJS 2 renderers.
 */
import type { Building, Fixture, Level, Opening, PlacedItem, Point2D, SitePlan, Wall, Zone, ZoneKind } from './schema.ts';
import { effectiveLevelFootprint } from './schema.ts';
import { buildingBounds, clusterPlacedItems, distanceM, formatLengthM, localToSite, polygonAreaM2, polygonCentroid } from './geometry.ts';

export type ZoneStyle = { fill: string; stroke: string; label: string; dash?: string };

export const ZONE_STYLES: Record<ZoneKind, ZoneStyle> = {
  living: { fill: '#f6f2e8', stroke: '#d6cbb4', label: '#5d5342' },
  bedroom: { fill: '#eef2f7', stroke: '#c7d2e0', label: '#455466' },
  kitchen: { fill: '#f4efe6', stroke: '#d5c7b2', label: '#60523f' },
  bath: { fill: '#e8f3f4', stroke: '#bdd7da', label: '#385d63' },
  utility: { fill: '#eceff1', stroke: '#c5ced3', label: '#4a5a63' },
  office: { fill: '#eef4ef', stroke: '#c4d6c7', label: '#3d5943' },
  garage: { fill: '#eaedee', stroke: '#c2cacd', label: '#46545a' },
  hallway: { fill: '#f3f2ef', stroke: '#d7d4cc', label: '#5b5850' },
  storage: { fill: '#efece8', stroke: '#cfc8bf', label: '#5a5248' },
  furniture: { fill: '#e7ded0', stroke: '#b8a890', label: '#5c4d3a', dash: '0.08 0.06' },
  rack: { fill: '#dde9ec', stroke: '#7fa4af', label: '#254e5a', dash: '0.08 0.06' },
  lawn: { fill: '#e8f0e2', stroke: '#b9cca9', label: '#4d6640' },
  garden: { fill: '#dfead6', stroke: '#a9c296', label: '#3f5a33' },
  patio: { fill: '#ede0ce', stroke: '#cbb496', label: '#68533a' },
  driveway: { fill: '#e5e3dc', stroke: '#c2beb2', label: '#5c584e' },
  deck: { fill: '#e9d9c2', stroke: '#c4aa87', label: '#634d34' },
  outdoor: { fill: '#edf2ea', stroke: '#c0cfb9', label: '#4b6144', dash: '0.18 0.12' },
  custom: { fill: '#eaf0f4', stroke: '#8daab8', label: '#375361', dash: '0.16 0.1' },
};

export const ROLE_COLORS: Record<string, string> = {
  router: '#1f5f8b',
  switch: '#20635c',
  ap: '#2b8a9b',
  panel: '#6b5b95',
  jack: '#b5651d',
  port: '#6b7e86',
  host: '#4c7c48',
  sensor: '#c45d3a',
  light: '#c98a1a',
  device: '#2f7d6e',
};

export type WallSegmentPiece = { a: Point2D; b: Point2D };
export type RenderedOpening = {
  opening: Opening;
  p1: Point2D;
  p2: Point2D;
  nx: number;
  ny: number;
  ux: number;
  uy: number;
  thickness: number;
  doorLeafEnd?: Point2D;
  doorArcPath?: string;
};

/**
 * Splits a wall into solid masonry pieces and geometric door/window openings.
 */
export function decomposeWall(wall: Wall): { segments: WallSegmentPiece[]; openings: RenderedOpening[] } {
  const len = distanceM(wall.a, wall.b);
  if (len <= 1e-6) return { segments: [], openings: [] };
  const ux = (wall.b[0] - wall.a[0]) / len;
  const uy = (wall.b[1] - wall.a[1]) / len;
  const nx = -uy;
  const ny = ux;
  const ptAt = (d: number): Point2D => [wall.a[0] + ux * d, wall.a[1] + uy * d];

  const sorted = [...wall.openings].sort((a, b) => a.offset_m - b.offset_m);
  const segments: WallSegmentPiece[] = [];
  const openings: RenderedOpening[] = [];
  let cursor = 0;

  for (const op of sorted) {
    const start = Math.max(cursor, Math.min(len, op.offset_m));
    const end = Math.max(start, Math.min(len, op.offset_m + op.width_m));
    if (start - cursor > 1e-3) {
      segments.push({ a: ptAt(cursor), b: ptAt(start) });
    }
    const p1 = ptAt(start);
    const p2 = ptAt(end);
    const w = end - start;
    const item: RenderedOpening = { opening: op, p1, p2, nx, ny, ux, uy, thickness: wall.thickness_m };
    if (op.kind === 'door' && w > 0.05 && op.swing !== 'none' && op.swing !== 'sliding') {
      const inward = op.swing.startsWith('in') ? 1 : -1;
      const fromRight = op.swing.endsWith('right');
      const hinge = fromRight ? p2 : p1;
      const latch = fromRight ? p1 : p2;
      const openEnd: Point2D = [hinge[0] + nx * inward * w, hinge[1] + ny * inward * w];
      const sweep = (inward === 1) !== fromRight ? 1 : 0;
      item.doorLeafEnd = openEnd;
      item.doorArcPath = `M ${latch[0].toFixed(3)} ${latch[1].toFixed(3)} A ${w.toFixed(3)} ${w.toFixed(3)} 0 0 ${sweep} ${openEnd[0].toFixed(3)} ${openEnd[1].toFixed(3)}`;
    }
    openings.push(item);
    cursor = end;
  }
  if (len - cursor > 1e-3) {
    segments.push({ a: ptAt(cursor), b: ptAt(len) });
  }
  return { segments, openings };
}

export function polygonPointsAttr(points: Point2D[]): string {
  return points.map(([x, y]) => `${x.toFixed(3)},${y.toFixed(3)}`).join(' ');
}

export function wallColor(kind: Wall['kind']): string {
  switch (kind) {
    case 'exterior': return '#23373f';
    case 'interior': return '#4b636d';
    case 'fence': return '#7d8e7a';
    case 'retaining': return '#6f6b63';
  }
}

export function pinColor(item: PlacedItem): string {
  return ROLE_COLORS[item.role.toLowerCase()] ?? ROLE_COLORS[item.kind.toLowerCase()] ?? '#20635c';
}

function escapeXml(value: string): string {
  return value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
}

function renderWallSvg(wall: Wall, showDimensions: boolean): string {
  const { segments, openings } = decomposeWall(wall);
  const stroke = wallColor(wall.kind);
  const dash = wall.kind === 'fence' ? ' stroke-dasharray="0.24 0.14"' : '';
  const parts: string[] = [];

  for (const seg of segments) {
    parts.push(`<line x1="${seg.a[0].toFixed(3)}" y1="${seg.a[1].toFixed(3)}" x2="${seg.b[0].toFixed(3)}" y2="${seg.b[1].toFixed(3)}" stroke="${stroke}" stroke-width="${wall.thickness_m}" stroke-linecap="square"${dash} />`);
  }
  for (const op of openings) {
    if (op.opening.kind === 'window') {
      const half = op.thickness * 0.48;
      parts.push(`<line x1="${op.p1[0].toFixed(3)}" y1="${op.p1[1].toFixed(3)}" x2="${op.p2[0].toFixed(3)}" y2="${op.p2[1].toFixed(3)}" stroke="#ffffff" stroke-width="${(op.thickness * 0.92).toFixed(3)}" />`);
      parts.push(`<line x1="${op.p1[0].toFixed(3)}" y1="${op.p1[1].toFixed(3)}" x2="${op.p2[0].toFixed(3)}" y2="${op.p2[1].toFixed(3)}" stroke="#5e96a8" stroke-width="${Math.max(0.04, op.thickness * 0.25).toFixed(3)}" />`);
      parts.push(`<line x1="${(op.p1[0] - op.nx * half).toFixed(3)}" y1="${(op.p1[1] - op.ny * half).toFixed(3)}" x2="${(op.p1[0] + op.nx * half).toFixed(3)}" y2="${(op.p1[1] + op.ny * half).toFixed(3)}" stroke="${stroke}" stroke-width="0.04" />`);
      parts.push(`<line x1="${(op.p2[0] - op.nx * half).toFixed(3)}" y1="${(op.p2[1] - op.ny * half).toFixed(3)}" x2="${(op.p2[0] + op.nx * half).toFixed(3)}" y2="${(op.p2[1] + op.ny * half).toFixed(3)}" stroke="${stroke}" stroke-width="0.04" />`);
    } else if (op.opening.kind === 'door') {
      const fromRight = op.opening.swing.endsWith('right');
      const hinge = fromRight ? op.p2 : op.p1;
      if (op.doorArcPath && op.doorLeafEnd) {
        parts.push(`<path d="${op.doorArcPath}" fill="none" stroke="#8aa0a8" stroke-width="0.035" stroke-dasharray="0.09 0.07" />`);
        parts.push(`<line x1="${hinge[0].toFixed(3)}" y1="${hinge[1].toFixed(3)}" x2="${op.doorLeafEnd[0].toFixed(3)}" y2="${op.doorLeafEnd[1].toFixed(3)}" stroke="#56493c" stroke-width="0.065" stroke-linecap="round" />`);
      } else {
        parts.push(`<line x1="${op.p1[0].toFixed(3)}" y1="${op.p1[1].toFixed(3)}" x2="${op.p2[0].toFixed(3)}" y2="${op.p2[1].toFixed(3)}" stroke="#8aa0a8" stroke-width="0.05" stroke-dasharray="0.14 0.1" />`);
      }
    } else {
      parts.push(`<line x1="${op.p1[0].toFixed(3)}" y1="${op.p1[1].toFixed(3)}" x2="${op.p2[0].toFixed(3)}" y2="${op.p2[1].toFixed(3)}" stroke="#a8b7bc" stroke-width="0.04" stroke-dasharray="0.12 0.1" />`);
    }
  }
  if (showDimensions) {
    const len = distanceM(wall.a, wall.b);
    if (len >= 0.8) {
      const mx = (wall.a[0] + wall.b[0]) / 2;
      const my = (wall.a[1] + wall.b[1]) / 2;
      const ux = (wall.b[0] - wall.a[0]) / len;
      const uy = (wall.b[1] - wall.a[1]) / len;
      const ox = -uy * 0.34;
      const oy = ux * 0.34;
      parts.push(`<text x="${(mx + ox).toFixed(3)}" y="${(my + oy).toFixed(3)}" text-anchor="middle" dominant-baseline="middle" font-size="0.28" font-family="ui-monospace,monospace" fill="#526a73">${escapeXml(formatLengthM(len))}</text>`);
    }
  }
  return parts.join('\n');
}

function renderFixtureSvg(fix: Fixture): string {
  const cx = fix.x_m + fix.width_m / 2;
  const cy = fix.y_m + fix.height_m / 2;
  const transform = fix.rotation_deg ? ` transform="rotate(${fix.rotation_deg} ${cx.toFixed(3)} ${cy.toFixed(3)})"` : '';
  if (fix.kind === 'tree') {
    const r = Math.min(fix.width_m, fix.height_m) / 2;
    return `<g${transform}><circle cx="${cx.toFixed(3)}" cy="${cy.toFixed(3)}" r="${r.toFixed(3)}" fill="#c5dbb7" fill-opacity="0.72" stroke="#7da16b" stroke-width="0.05" /><circle cx="${cx.toFixed(3)}" cy="${cy.toFixed(3)}" r="${(r * 0.16).toFixed(3)}" fill="#6d5640" /></g>`;
  }
  if (fix.kind === 'stairs') {
    const treads = Math.max(4, Math.round(fix.height_m / 0.28));
    const lines: string[] = [
      `<rect x="${fix.x_m.toFixed(3)}" y="${fix.y_m.toFixed(3)}" width="${fix.width_m.toFixed(3)}" height="${fix.height_m.toFixed(3)}" fill="#f3f0e9" stroke="#7f8e94" stroke-width="0.05" />`,
    ];
    for (let i = 1; i < treads; i++) {
      const y = fix.y_m + (fix.height_m * i) / treads;
      lines.push(`<line x1="${fix.x_m.toFixed(3)}" y1="${y.toFixed(3)}" x2="${(fix.x_m + fix.width_m).toFixed(3)}" y2="${y.toFixed(3)}" stroke="#9aa8ae" stroke-width="0.035" />`);
    }
    if (fix.label) {
      lines.push(`<text x="${cx.toFixed(3)}" y="${cy.toFixed(3)}" text-anchor="middle" dominant-baseline="middle" font-size="0.28" font-weight="700" fill="#445861">${escapeXml(fix.label)}</text>`);
    }
    return `<g${transform}>${lines.join('')}</g>`;
  }
  const fill = fix.kind === 'rack' || fix.kind === 'panel' ? '#d4e4e8' : '#e6ddd0';
  const stroke = fix.kind === 'rack' || fix.kind === 'panel' ? '#4d7c8a' : '#a99a84';
  const label = fix.label ? `<text x="${cx.toFixed(3)}" y="${cy.toFixed(3)}" text-anchor="middle" dominant-baseline="middle" font-size="0.26" fill="#3a4c54">${escapeXml(fix.label)}</text>` : '';
  return `<g${transform}><rect x="${fix.x_m.toFixed(3)}" y="${fix.y_m.toFixed(3)}" width="${fix.width_m.toFixed(3)}" height="${fix.height_m.toFixed(3)}" rx="0.08" fill="${fill}" stroke="${stroke}" stroke-width="0.045" />${label}</g>`;
}

function renderZoneSvg(zone: Zone, isNested: boolean): string {
  const style = ZONE_STYLES[zone.kind] ?? ZONE_STYLES.custom;
  const fill = zone.color || style.fill;
  const dash = (isNested || style.dash) ? ` stroke-dasharray="${style.dash ?? '0.14 0.1'}"` : '';
  const [cx, cy] = polygonCentroid(zone.polygon);
  const area = polygonAreaM2(zone.polygon);
  const areaText = area >= 1.5 && !isNested ? `<text x="${cx.toFixed(3)}" y="${(cy + 0.38).toFixed(3)}" text-anchor="middle" font-size="0.26" fill="${style.label}" opacity="0.78">${area.toFixed(1)} m²</text>` : '';
  return `<g>
    <polygon points="${polygonPointsAttr(zone.polygon)}" fill="${fill}" fill-opacity="${isNested ? '0.62' : '0.88'}" stroke="${style.stroke}" stroke-width="${isNested ? '0.05' : '0.04'}"${dash} />
    <text x="${cx.toFixed(3)}" y="${cy.toFixed(3)}" text-anchor="middle" dominant-baseline="middle" font-size="${isNested ? '0.26' : '0.36'}" font-weight="600" fill="${style.label}">${escapeXml(zone.name)}</text>
    ${areaText}
  </g>`;
}

/**
 * Exports a clean, standalone architectural SVG for either a single level
 * or the entire property overview (outdoor + all buildings at a given story ordinal).
 */
export function exportSitePlanSvg(
  plan: SitePlan,
  items: PlacedItem[],
  options: { levelId?: string | null; ordinal?: number; showDimensions?: boolean } = {},
): string {
  const showDimensions = options.showDimensions ?? true;
  const singleLevel: Level | undefined = options.levelId
    ? plan.levels.find(l => l.id === options.levelId)
    : undefined;
  const buildingById = new Map(plan.buildings.map(b => [b.id, b]));

  let vbX = -1;
  let vbY = -1;
  let vbW = plan.site.width_m + 2;
  let vbH = plan.site.height_m + 2;
  const body: string[] = [];

  if (singleLevel) {
    const bld = singleLevel.building_id ? buildingById.get(singleLevel.building_id) : undefined;
    if (bld) {
      const b = buildingBounds(bld);
      vbX = b.minX - 1.2;
      vbY = b.minY - 1.2;
      vbW = b.width + 2.4;
      vbH = b.height + 2.4;
      const lvlFp = effectiveLevelFootprint(singleLevel, bld);
      if (singleLevel.footprint && singleLevel.footprint.length >= 3) {
        body.push(`<polygon points="${polygonPointsAttr(bld.footprint)}" fill="#e9eff0" stroke="#9fb3bb" stroke-width="0.06" stroke-dasharray="0.22 0.14" />`);
      }
      if (lvlFp) {
        body.push(`<polygon points="${polygonPointsAttr(lvlFp)}" fill="#ffffff" stroke="#b9c7cc" stroke-width="0.06" />`);
      }
    }
    const zones = plan.zones.filter(z => z.level_id === singleLevel.id);
    for (const z of zones.filter(z => !z.parent_id)) body.push(renderZoneSvg(z, false));
    for (const z of zones.filter(z => Boolean(z.parent_id))) body.push(renderZoneSvg(z, true));
    for (const f of plan.fixtures.filter(f => f.level_id === singleLevel.id)) body.push(renderFixtureSvg(f));
    for (const w of plan.walls.filter(w => w.level_id === singleLevel.id)) body.push(renderWallSvg(w, showDimensions));
    for (const c of clusterPlacedItems(items.filter(i => i.level_id === singleLevel.id))) {
      const color = pinColor(c.items[0]);
      const label = c.items.length > 1 ? String(c.items.length) : c.items[0].label.slice(0, 1).toUpperCase();
      body.push(`<g><circle cx="${c.x_m.toFixed(3)}" cy="${c.y_m.toFixed(3)}" r="0.28" fill="${color}" stroke="#ffffff" stroke-width="0.06" /><text x="${c.x_m.toFixed(3)}" y="${c.y_m.toFixed(3)}" text-anchor="middle" dominant-baseline="middle" font-size="0.24" font-weight="700" fill="#ffffff">${escapeXml(label)}</text></g>`);
    }
  } else {
    const ordinal = options.ordinal ?? 0;
    const siteLevel = plan.levels.find(l => l.building_id === null);
    if (siteLevel) {
      const zones = plan.zones.filter(z => z.level_id === siteLevel.id);
      for (const z of zones.filter(z => !z.parent_id)) body.push(renderZoneSvg(z, false));
      for (const z of zones.filter(z => Boolean(z.parent_id))) body.push(renderZoneSvg(z, true));
      for (const f of plan.fixtures.filter(f => f.level_id === siteLevel.id)) body.push(renderFixtureSvg(f));
      for (const w of plan.walls.filter(w => w.level_id === siteLevel.id)) body.push(renderWallSvg(w, false));
    }
    for (const bld of plan.buildings) {
      const lvl = plan.levels.find(l => l.building_id === bld.id && l.ordinal === ordinal);
      const transform = `translate(${bld.origin_m[0]} ${bld.origin_m[1]}) rotate(${bld.rotation_deg})`;
      if (!lvl) {
        const worldFp = bld.footprint.map(p => localToSite(p, bld));
        const [cx, cy] = polygonCentroid(worldFp);
        body.push(`<g opacity="0.45"><polygon points="${polygonPointsAttr(worldFp)}" fill="#e9eff1" stroke="#8ea1a8" stroke-width="0.08" stroke-dasharray="0.25 0.15" /><text x="${cx.toFixed(3)}" y="${cy.toFixed(3)}" text-anchor="middle" font-size="0.45" fill="#526871">${escapeXml(bld.name)} (roof)</text></g>`);
        continue;
      }
      const lvlFp = effectiveLevelFootprint(lvl, bld);
      const inner: string[] = [];
      if (lvl.footprint && lvl.footprint.length >= 3) {
        inner.push(`<polygon points="${polygonPointsAttr(bld.footprint)}" fill="#e9eff0" stroke="#9fb3bb" stroke-width="0.06" stroke-dasharray="0.22 0.14" />`);
      }
      if (lvlFp) {
        inner.push(`<polygon points="${polygonPointsAttr(lvlFp)}" fill="#ffffff" stroke="#b9c7cc" stroke-width="0.06" />`);
      }
      const zones = plan.zones.filter(z => z.level_id === lvl.id);
      for (const z of zones.filter(z => !z.parent_id)) inner.push(renderZoneSvg(z, false));
      for (const z of zones.filter(z => Boolean(z.parent_id))) inner.push(renderZoneSvg(z, true));
      for (const f of plan.fixtures.filter(f => f.level_id === lvl.id)) inner.push(renderFixtureSvg(f));
      for (const w of plan.walls.filter(w => w.level_id === lvl.id)) inner.push(renderWallSvg(w, showDimensions));
      for (const c of clusterPlacedItems(items.filter(i => i.level_id === lvl.id))) {
        const color = pinColor(c.items[0]);
        const label = c.items.length > 1 ? String(c.items.length) : c.items[0].label.slice(0, 1).toUpperCase();
        inner.push(`<g><circle cx="${c.x_m.toFixed(3)}" cy="${c.y_m.toFixed(3)}" r="0.3" fill="${color}" stroke="#ffffff" stroke-width="0.06" /><text x="${c.x_m.toFixed(3)}" y="${c.y_m.toFixed(3)}" text-anchor="middle" dominant-baseline="middle" font-size="0.25" font-weight="700" fill="#ffffff">${escapeXml(label)}</text></g>`);
      }
      body.push(`<g transform="${transform}">${inner.join('\n')}</g>`);
    }
  }

  return `<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="${vbX.toFixed(2)} ${vbY.toFixed(2)} ${vbW.toFixed(2)} ${vbH.toFixed(2)}" font-family="Inter, system-ui, sans-serif">
  <rect x="${vbX.toFixed(2)}" y="${vbY.toFixed(2)}" width="${vbW.toFixed(2)}" height="${vbH.toFixed(2)}" fill="#f5f8f6" />
  ${body.join('\n  ')}
</svg>
`;
}
