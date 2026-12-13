# `siteplan.v1` — Portable Digital Floor Plan Format

`siteplan.v1` is a lightweight, metric, versioned JSON format describing a property lot, outdoor areas, multiple buildings, multiple stories (`z`-axis), architectural walls with doors/windows, overlapping named zones, and fixtures.

It is designed for **zero-friction cross-project sharing** between:
- **`cq_homenet`** (Python / FastAPI / SQLite / Svelte 5) — network devices, racks, patch panels, wall jacks, hosts, and documented cabling.
- **`chains-automation`** (Go / SolidJS 2.0, ADR 0004) — home automation devices, sensors, actuators, lights, and scenes.

A single `property.siteplan.v1.json` file can be exported from either app and imported (or mounted read-only) into the other.

---

## 1. Coordinate System & Units

- **All spatial units are real-world meters** (`unit: "m"`).
- **Site frame**: Right-handed 2D screen coordinates on the property lot:
  - `(0, 0)` is the top-left corner of the lot.
  - `+x` points right (East when `north_deg = 0`), `+y` points down (South).
  - `site.north_deg` rotates the North compass rose clockwise in degrees.
- **Building local frame**: Each `Building` has an `origin_m: [x, y]` in the site frame, a `rotation_deg` angle, and a `footprint` polygon in building-local meters.
  - Every `Level` linked to a `building_id` stores its walls, zones, fixtures, and device placements in that **building's local meters**, so buildings can be rotated or repositioned on the lot without rewriting room measurements.
  - Outdoor levels have `building_id: null` and store geometry directly in site meters.
- **Vertical axis (`z`-axis)**:
  - Each `Level` has an integer `ordinal` (`-1` basement, `0` 1st floor / ground level, `1` 2nd floor, …), `elevation_m` (floor slab height relative to ground datum), and an optional `footprint` polygon override (`Point2D[] | null`) when a story (such as a 2nd floor, loft, or basement) has a smaller or different slab footprint than the building's main footprint.
  - Each `DevicePlacement` stores an optional `z_m` (meters above the level's floor slab, e.g., `1.6 m` for top of rack, `2.4 m` for ceiling AP) and `mount` (`floor | shelf | rack | wall | ceiling | desk | outdoor`).

---

## 2. Dotted Location Hierarchy & `chains-automation` Compatibility

Locations form a `.`-separated path tree such as:

```
House_ground.bedroom.table
House_ground.bedroom.table.shelf_2
House_upper.office.desk
Garage_ground.workbench
Garden.patio.north_corner
```

### Segment Rules (1:1 with `chains-automation` ADR 0004)

Every segment in `level.path_prefix`, `zone.slug`, and `placement.location_segments` MUST satisfy:
1. Trimmed, non-empty, `1..128` UTF-8 bytes.
2. Maximum `32` segments in a complete path.
3. No control characters (`< 0x20` or `0x7F`).
4. No wildcard tokens (`*` or `**`) and no literal `.` characters (so `strings.Split(path, ".")` / `path.split(".")` round-trips losslessly with `Placement.Location []string`).

### Sibling Uniqueness Invariant

For every zone, its resolved path is:

```
level.path_prefix + [ancestor.slug, ..., zone.slug]
```

Every resolved dotted zone path MUST be unique across the entire plan. Identical slugs in different scopes (for example `House_ground.bathroom` and `House_upper.bathroom`) are valid because their full paths differ; duplicate sibling paths (two zones resolving to `House_ground.bedroom`) are rejected with HTTP `422`.

---

## 3. Overlapping Zones & Custom Leaf Segments

- **Overlapping zones**: Multiple zones on the same level may spatially overlap — either hierarchically (`table` with `parent_id = bedroom` → `House_ground.bedroom.table`) or independently (`west_wing` overlapping `bedroom` and `office`).
- When placing a device at `(level_id, x_m, y_m)`, `resolveOverlappingZones()` returns **all** containing zones ordered most-specific first (deepest path, then smallest polygon area).
- The user can pick any overlapping zone candidate **and** edit or append custom leaf segments not drawn in the floor plan (e.g., `.shelf_2`, `.rack_u4`, `.behind_tv`).

---

## 4. Co-located Devices (Shelves, Racks, Media Cabinets)

Multiple devices may occupy the exact same `(level_id, x_m, y_m)` coordinates (or sit within `0.35–0.45 m` of each other).

- Backend storage (`device_placements`) keys strictly by `record_id` with **no uniqueness constraint on coordinates**.
- The renderer (`clusterPlacedItems()`) groups nearby items into a single stack badge showing the count (`3`) and opens a floating **Stack Popover** sorted top-to-bottom by `z_m`.

---

## 5. JSON Schema Summary (`siteplan.v1`)

```json
{
  "format": "siteplan",
  "version": 1,
  "unit": "m",
  "name": "Home Property",
  "site": { "width_m": 30, "height_m": 22, "north_deg": 0, "grid_m": 0.25 },
  "buildings": [
    {
      "id": "bld_house",
      "name": "House",
      "origin_m": [4, 4],
      "rotation_deg": 0,
      "footprint": [[0, 0], [11, 0], [11, 8.5], [0, 8.5]]
    }
  ],
  "levels": [
    {
      "id": "lvl_outdoor",
      "building_id": null,
      "name": "Garden & Grounds",
      "ordinal": 0,
      "elevation_m": 0,
      "ceiling_height_m": null,
      "path_prefix": ["Garden"]
    },
    {
      "id": "lvl_house_0",
      "building_id": "bld_house",
      "name": "House — Ground Floor",
      "ordinal": 0,
      "elevation_m": 0,
      "ceiling_height_m": 2.5,
      "path_prefix": ["House_ground"]
    }
  ],
  "walls": [
    {
      "id": "w_north",
      "level_id": "lvl_house_0",
      "a": [0, 0],
      "b": [11, 0],
      "thickness_m": 0.24,
      "kind": "exterior",
      "openings": [
        { "id": "op_win1", "kind": "window", "offset_m": 2.0, "width_m": 1.8, "swing": "none" }
      ]
    }
  ],
  "zones": [
    {
      "id": "z_bedroom",
      "level_id": "lvl_house_0",
      "parent_id": null,
      "slug": "bedroom",
      "name": "Bedroom",
      "kind": "bedroom",
      "polygon": [[0, 0], [4.5, 0], [4.5, 4.2], [0, 4.2]]
    },
    {
      "id": "z_table",
      "level_id": "lvl_house_0",
      "parent_id": "z_bedroom",
      "slug": "table",
      "name": "Table",
      "kind": "furniture",
      "polygon": [[2.4, 1.4], [3.8, 1.4], [3.8, 2.3], [2.4, 2.3]]
    }
  ],
  "fixtures": [
    {
      "id": "fix_stairs",
      "level_id": "lvl_house_0",
      "kind": "stairs",
      "label": "↑ 2F",
      "x_m": 4.6,
      "y_m": 1.0,
      "width_m": 1.1,
      "height_m": 2.8,
      "rotation_deg": 0,
      "connects_level_id": "lvl_house_1"
    }
  ]
}
```

### Device Placement Payload (`PUT /api/v1/placements/{record_id}`)

```json
{
  "level_id": "lvl_house_0",
  "x_m": 3.1,
  "y_m": 1.85,
  "z_m": 0.75,
  "mount": "shelf",
  "location_segments": ["House_ground", "bedroom", "table", "shelf_2"]
}
```

---

## 6. Reusing the Core in `chains-automation`

The TypeScript package in `web/src/siteplan/` (`schema.ts`, `geometry.ts`, `svg.ts`) has **zero Svelte or external runtime dependencies**.

To integrate in `../chains-automation`:
1. Copy or publish `web/src/siteplan/` into `chains-automation/web/src/siteplan/`.
2. Extend Go `Placement` (ADR 0004) with optional spatial fields (`LevelID`, `XM`, `YM`, `ZM`, `Mount`) alongside the existing `Location []string` (which maps 1:1 to `location_segments`).
3. Render the same `siteplan.v1.json` in SolidJS 2.0 using `decomposeWall()`, `ZONE_STYLES`, `resolveOverlappingZones()`, `clusterPlacedItems()`, and `exportSitePlanSvg()`.


## Managed plan synchronization

Run the database migration through 0007 before starting this version.
Existing placements are associated with the first synchronized property. Check
the configured property before upgrading. Changing properties parks placements
in SQLite, including when both maps use the same floor ID. Missing floors
appear under Reassign and returning floors recover their previous coordinates.
Saving a new placement replaces that device's parked location on this property.
The upstream ETag and revision are committed alongside the validated geometry.
Walls can include an optional material name. The backend accepts all 30 Studio
fixture kinds and 1 cm walls.
