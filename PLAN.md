# PLAN — IFC indoor walking-network prototype

Source of truth for requirements: [SPEC.md](SPEC.md). This file orders the work; [PROGRESS.md](PROGRESS.md) tracks status.

## Findings that shape the plan (from Phase 1 inspection)

| Topic | Finding in `data/20210219Architecture.ifc` | Consequence |
|---|---|---|
| Schema / source | IFC2X3, Revit 2019 export (CoordinationView 2.0), 113 MB, loads in ~4 s | `IfcWallStandardCase` exists; no `IfcMapConversion` in schema |
| Units | Length unit = FOOT (×0.3048). IFC attributes (e.g. `Elevation`) are in feet; IfcOpenShell geometry output is in metres | Convert attributes explicitly; verify geometry units in Phase 3 |
| Storeys | 8: Level 1 (0 ft) … Level 7A (100 ft), Level 7 (111 ft). Name order ≠ elevation order | Sort by elevation; exact/case-insensitive match only (no substring: "Level 7" ≠ "Level 7A") |
| Containment | 0 unassigned elements. Most elements contained directly in storeys; 415 proxies contained in `IfcSpace`; curtain-wall parts, sub-stairs and roof slabs via aggregation; openings via host | Membership resolved transitively through explicit relationships; path recorded |
| Slabs | All 24 `IfcSlab` are `PredefinedType=ROOF`, aggregated in `IfcRoof` (Levels 2, 3, 7). **No floor slabs** | Slabs cannot be the floor footprint. Footprint depends on `IfcSpace` |
| Spaces | 187: Level 1 = 95, Level 2 = 91, Level 6 = 1, none on Levels 3–5, 7, 7A | Floor polygon only feasible for Levels 1–2; others must report "footprint unavailable" |
| Walls | 1578 (1392 standard case). `Pset_WallCommon.IsExternal` present on all: 262 true / 1316 false. Revit "Top Constraint" shows walls spanning storeys | Classification available. Multi-storey walls only belong to their base storey — report, do not reassign |
| Doors | 435 `IfcDoor`; 427 fill openings (opening → host wall via `IfcRelVoidsElement`); 8 without `FillsVoids` (curtain-wall doors, 6 aggregated in `IfcCurtainWall`) | Door→opening→wall chain available for most doors |
| Openings | 766: 754 in `IfcWallStandardCase`, 2 in `IfcWall`, 10 in slabs; filled by 427 doors + 131 windows | Opening-aware walls must only use **door-filled** openings (never windows) |
| Lifts | **0 `IfcTransportElement`.** Elevator families exported as `IfcBuildingElementProxy` (`LandingDoor2L/2R`, `CarDoor`, `CabinFront`) + 4 `IfcColumn` "ElevatorCoordinateSystem" (false positives) | Only label-based lift candidates exist — must be flagged as such |
| Lift data quality | 7 landing doors contained in Level 1 are physically at Z ≈ 19.7 ft (Level 2) | Report containment/elevation mismatch; do not reassign |
| Stairs | 60 `IfcStair` (30 are sub-stairs aggregated in a parent stair); 0 `IfcStairFlight` | Display parent stairs; avoid double-counting |
| Other obstacles | 178 `IfcCurtainWall`, 349 `IfcColumn`, 89 `IfcRailing`, 201 furnishings, 1462 proxies | Decide which count as "clearly identified fixed obstacles" (configurable) |
| Georeferencing | `IfcSite` "Default" with RefLat/Long 42°24′N, 71°15′W (Revit default location — Boston); no map conversion | Treat as **not reliable**. Use a clearly labelled synthetic local coordinate display |
| Relationships absent | 0 `IfcRelSpaceBoundary`, 0 `IfcRelReferencedInSpatialStructure`, 0 `IfcZone` | No space↔door/wall adjacency from IFC; no explicit multi-storey references |
| Performance | First `create_shape` call ~5 s (initialisation); later shapes ms | Use `ifcopenshell.geom.iterator` with an element filter and multiple cores |

Default target storey: **Level 1** (95 spaces, 120 doors, 38 lift label candidates).

## Decisions (reviewed after Phase 1)

1. **Lift access**: use name-based `Elevator_LandingDoor*` proxies as lift access points, always flagged `identification = label_only`. Other elevator-labelled objects (car doors, cabins, columns) are context only, never access points.
2. **Extra obstacles**: subtract `IfcCurtainWall` and `IfcColumn` (configurable, separate layers). Railings/furnishings/proxies are not obstacles.
3. **Wall 2D method** (revised in Phase 3 on evidence; simplified 2026-10-22): a horizontal section at walking height would open 58 of 66 Level 1 window openings (sills at 0.71 m) and 48 unfilled openings, violating the "never window openings" rule. Instead: walls are meshed **solid** (`disable-opening-subtractions`); the single opening-aware result subtracts footprints of **door-filled openings that span walking height** (storey world Z + 1.0 m) from their related hosts. The solid-wall comparison has been removed; door eligibility and blockage analysis are unchanged.
4. **Version control**: git repository; commit at the end of each phase. The large IFC model is git-ignored; Level 1 sample outputs in `ifc_indoor_network/output/` are committed.

## Decision (reviewed after Phase 2)

5. **Misplaced landing doors**: 7 of Level 1's 16 `Elevator_LandingDoor*` proxies are placed at Z ≈ 6.0 m (Level 2 height) although contained in Level 1. Decision: report and flag them, but do **not** connect them to the Level 1 network (status `excluded_placement_inconsistent`). This excludes; it never reassigns.

## Decision (reviewed after Phase 5)

7. **Room / corridor network**: the opening-aware walkable polygon is split at door cuts into regions (rooms and corridors are then joined only through doorways). Regions with rectangularity ≥ 0.85 and aspect ≤ 3 are **rooms**: one centre node (centroid, or point-on-surface if it falls in a hole) plus straight spokes to each adjacent open doorway. All other regions are **corridors** (incl. the central corridor, which is not an `IfcSpace`): pygeoops centreline with stronger pruning (`min_branch_length=2.0`, `simplifytolerance=0.1`), possible because doorways are no longer inside the polygon. Freestanding columns stay holes, so the centreline loops around them (user preference; a fill-and-detour variant was tried and reverted). Room/corridor classification is purely geometric and labelled as such.

## Decision (reviewed after Phase 3)

6. **Floor footprint source = wall envelope (option B)**, because `IfcSpace` is not reliable enough (Level 1 main circulation is not modelled as a space: spaces ≈ 2,730 m² vs envelope ≈ 6,600 m²). Footprint = filled outer rings of the union of wall + curtain-wall + column footprints that span walking height (columns added after real-model testing: facade walls often stop at columns), flagged `footprint_source = derived_from_wall_envelope`. A 0.02 m morphological closing seals sub-centimetre envelope gaps (without it Level 1 loses the corridor/lobby, ~2,000 m²); it is applied only to the envelope, never to the walkable polygon. Revised after real-model testing (user decision): the footprint is the union of the wall envelope and FLOOR/BASESLAB slabs (`wall_envelope_and_floor_slabs`), because open levels have almost no enclosing walls. Either part alone is used if the other is missing, otherwise `unavailable`. `IfcSpace` stays a separate layer and is compared in diagnostics.

## Phases

Each phase ends with runnable code, tests passing, and an inspected output. Do not start a phase until its dependencies are validated.

### Phase 1 — Environment, IFC inspection, storey inventory ✅
- **Deliverables**: `.venv`, `ifc_indoor_network/{config.py, ifc_reader.py, main.py, requirements.txt, tests/}`, `output/inventory.json`.
- **Validation**: unit tests (synthetic IFC4 model) + integration test on the sample; CLI error paths (no match, ambiguous, bad path).
- **Done when**: schema, units, buildings, storeys (name/GlobalId/elevation), category counts per storey, membership paths, unassigned elements, label/pset summaries and lift candidates are printed and written to JSON; storey selection works by exact / case-insensitive name or GlobalId with helpful errors.

### Phase 2 — Semantic element extraction for the selected storey ✅
- **Depends on**: Phase 1.
- **Deliverables**: `ifc_reader.py` extraction functions returning plain records (no geometry) for walls (IsExternal → internal/external/unknown), slabs (with predefined type), spaces, doors (opening + host wall via `IfcRelFillsElement`/`IfcRelVoidsElement`), lifts (explicit + label candidates, flagged), stairs (parent/child), candidate obstacles; relevant psets; membership path per element. Written to `output/summary.json` (`extraction`; per-element records are no longer exported).
- **Validation**: counts match Phase 1 per-storey counts; doors without relationships listed; tests on synthetic model.
- **Done when**: every record has GlobalId, name, entity, predefined/object type, storey, membership path and extraction status; nothing is assigned to the storey without an explicit relationship.

### Phase 3 — Geometry extraction → 2D Shapely (+ minimal viewer) ✅
- **Depends on**: Phase 2.
- **Deliverables**: `geometry_processing.py`: IfcOpenShell iterator (world coords) for selected GlobalIds; per element: 3D bounds/z-range, 2D footprint (XY projection) and, for walls, a horizontal section at walking height; door representative point/line; failures recorded per element. GeoDataFrames per category in a local CRS (metres). Minimal `visualisation.py` Folium map in a synthetic `CRS.Simple` frame to inspect outputs.
- **Validation**: unit sanity (door widths ≈ 0.8–1.8 m, storey Z matches), valid geometry counts, visual check that walls/spaces align; compare section-vs-projection for walls with door openings.
- **Done when**: Level 1 walls, spaces, doors, stairs, lift candidates render in correct relative positions with failure counts reported.

### Phase 4 — Floor footprint and walkable polygons ✅
- **Depends on**: Phase 3.
- **Deliverables**: footprint = wall envelope ∪ FLOOR/BASESLAB footprints (decision 6), either source alone, or unavailable if neither exists; one walkable area = footprint − (walls and configured obstacles, each host minus its own door cuts: door-filled openings spanning walking height, or doors aggregated in curtain walls). Repair (`make_valid`), sliver removal with configurable tolerance, area-loss logging.
- **Validation**: areas before/after, component counts, eligible doorways visibly open, no aggressive buffering.
- **Done when**: the walkable area and layers are inspected, and a storey lacking both footprint sources reports "footprint unavailable" cleanly.

### Phase 5 — Centreline with pygeoops ✅
- **Depends on**: Phase 4.
- **Deliverables**: `network_generation.py` — regions split at door cuts (decision 7); room centre nodes + door spokes; `pygeoops.centerline(geometry, densify_distance, min_branch_length, simplifytolerance, extend)` (signature verified in 0.6.0) per corridor region; stable IDs (`R###`, `R###.N`, `R###.C#`); failures/empties reported.
- **Validation**: runtime, region/door adjacency counts, visual overlay.
- **Done when**: every corridor region has a centreline or a recorded reason; every room region has a node; door adjacency reported.

### Phase 6 — Door and lift connectors ✅
- **Depends on**: Phase 5.
- **Deliverables**: door → corridor centreline connectors for doors adjacent to corridor regions (nearest point via `shapely.ops.nearest_points`), connector line, distance, status vs configurable max snap distance; room spokes from Phase 5 reused for room sides; flag points outside walkable polygon. Lift connection only from explicit (or approved label-based) access geometry — never shaft centres.
- **Done when**: every door has a connector or a recorded failure reason.

### Phase 7 — Full interactive 2D visualisation ✅
- **Depends on**: Phases 3–6.
- **Deliverables**: Folium HTML with all layers listed in SPEC §7, popups (GlobalId, name, entity, storey, properties, status), legend, summary panel.
- **Done when**: `output/floor_plan.html` opens and every layer toggles and inspects correctly.

### Phase 8 — Diagnostics report
- **Depends on**: Phases 2–6.
- **Deliverables**: `diagnostics.py` console + `output/diagnostics.json` covering SPEC §9 (incl. unconnected doors, centreline components without doors, disconnected walkable areas).
- **Done when**: every SPEC §9 item is present or explicitly marked unavailable with reason.

### Phase 9 — Optional Plotly 3D view ✅
- **Depends on**: Phase 3 (+ 5 for centreline). Only if effort is reasonable.
- **Deliverables**: `output/floor_plan_3d.html` with filterable element types.

### Phase 10 — README and acceptance review
- **Deliverables**: README (setup, config, run, outputs, interpreting missing relationships/failures); walk SPEC §13 acceptance criteria; final summary + next three improvements.

### Phase 11 — Review and simplify logic ✅
- **Scope**: split long functions (`build_network`, `build_connectors`, `extract_geometry`, `build_floor_plan`, `main`, `build_3d_view`), share duplicated helpers (`_edges`, predefined-type and lift-label helpers), remove the unused `door_lines` frame and unused imports. A second pass reduced total size further (inventory helpers folded together, per-stage console reports shortened to one line each, shared GeoDataFrame constructor). No algorithm changes.
- **Done when**: tests pass and key `summary.json` metrics on the sample storey and four additional validation storeys stay within ~2% (±1 count) of the pre-change run. Result: identical on all five.

### Phase 12 — Streamline config; hard-code tested heuristics ✅
- **Deliverables**: `heuristics.py` holds tuned constants (corridor shaping, geometry tolerances, snap limits, reporting/Revit specifics). `config.py` keeps only settings a building owner may change for another model (storey, output dir, obstacle classes, lift naming, walking height, clear width, room rule, envelope closing, minimum component area, 3D categories). Values unchanged; README, tests and PROGRESS.md updated.
- **Done when**: metrics identical to the end of Phase 11 and no unused setting remains in `config.py`. Result: identical on all five; `config.py` has 13 settings (was ~45), `heuristics.py` 25 constants.

### Phase 13 — Precinct site-plan mode
- **Depends on**: Phases 1–7 and 12. Independent of Phases 8 and 10.
- **Site rule update (2026-12-02)**: exclude ramps whose `SGPset_Ramp.Vehicular` is boolean true, report missing/invalid values, and expand footprints using configurable `SITE_BUFFER_M` (default 0.2 m) before union per elevation band. Restore site centreline pruning, except the expensive parallel-leaf pass; building-mode pruning is unchanged.
- **Scope**: second extraction mode for precinct site-plan IFCs. The whole model is processed with no storey selection. Walkable elements are `IfcRamp`, `IfcSlab` and `IfcCivilElement`, and the network is a centreline through their union. No door, room or lift logic.
  - **Mode switch**: `main.py --mode {building,site}`, default `building`. Site mode rejects `--storey`, `--storey-id` and `--list-storeys` (exit 2). A new `run_site_pipeline` sits next to `run_storey_pipeline` and writes `inventory.json`, `summary.json` and `site_plan.html`.
  - **Config-driven rules**: `config.py` gets `SITE_ELEMENT_RULES` (class → `None` for every element, or a list of `PredefinedType`/`ObjectType` labels; default `IfcRamp: None`, `IfcCivilElement: ["FOOTPATH"]`; `IfcSlab` is not selected), `SITE_EXCLUDE_NAME_PATTERNS` and `SITE_MIN_CLEAR_WIDTH_M`. One generic filter applies them, so adding a class or label needs no code change. (Revised after the first site run: slabs on the sample were all `NOTDEFINED` and the civil elements carry their category in `ObjectType`, e.g. `FOOTPATH`, `INTERNALDRAIN`, `DRIVEWAY`.) Tuned constants go in `heuristics.py`. `IfcRamp` and `IfcCivilElement` are added to `INVENTORY_CATEGORIES`.
  - **`ifc_reader`** (semantics only): `extract_site_elements(model, config)` over the whole model. It records type, `PredefinedType`, name and GlobalId, plus included/excluded and the reason. `IfcCivilElement` exists only in IFC4X3, so it is guarded like `elements()` and reported as "type not in schema" on other schemas. No storey assignment is made, which is a documented exception to the storey-membership rule.
  - **`geometry_processing`**: `extract_site_geometry` reuses `iterate_meshes`, `mesh_footprint`, `polygonal_part`, `clean_polygons` and `fill_outer_rings`. It takes the full XY projection of each mesh (not the walking-height cut of `_element_footprint`) and unions the footprints. Per-element Z range is kept for the report. Overlaps at different elevations (bridges, stacked decks) are unioned per Z band and reported, never merged silently.
  - **`network_generation`**: `build_site_network` reuses `_corridor_centreline` (storey-independent) on each connected component, and `_build_regions` for stable ids. It skips door splitting, room classification and lift connectors.
  - **`visualisation`**: reuse `build_floor_map` with the label "Whole model"; site output is 2D only.
  - **Diagnostics**: `summary.json` records included/excluded counts per type, elements without geometry, overlap bands and disconnected components.
  - **Test model**: `data/D24026_AR_SITE_BMC73.ifc.bin.ifc`. Confirm its schema and element types before detailed design.
- **Deliverables**: the above, tests (synthetic IFC4X3 ramp/slab/civil fixtures for reader, geometry and network; filter and Z-overlap cases; IFC2X3 without `IfcCivilElement`; `--mode` argparse cases; skip-if-absent sample integration test), a README section, SPEC section, and sample outputs in `output/site/`.
- **Done when**: `main.py --mode site --ifc <site.ifc>` produces a centreline network for the whole model, building-mode outputs and metrics are unchanged, all existing tests (59) still pass, and PROGRESS.md and the `Phase 13: precinct site-plan mode` commit are done.

### Phase 14 — Combined site + building map
- **Depends on**: Phases 6 and 13.
- **Scope**: one combined HTML map of the site network plus the ground storey of each building model (`D24026_AR_BLK144A/144B/145A_LOWZONE_BMC73`). All files share one local XY frame (no transform), so models are overlaid on XY only (building ground storeys sit 0.1–1.5 m above the site platforms; Z is not used).
  - **Manifest**: `combine_config.COMBINE_SITE_IFC` and `COMBINE_BUILDINGS` (name, ifc, one storey each). A storey that does not match fails with the available names.
  - **CLI**: `--mode combine`; `--ifc`, `--storey*` and `--list-storeys` are rejected; combined output is 2D only.
  - **Refactor**: `run_storey_pipeline` and `run_site_pipeline` are split so a compute function returns the frames and summaries (outputs unchanged).
  - **`combine.py`**: concatenates frames per key, adds a `source` column, prefixes ids per source. One model is loaded at a time.
  - **Map**: reuses `build_floor_map`; layer names carry the source so each building toggles separately.
  - **Out of scope**: site-to-building links (later: proximity rules joining dangling endpoints), any gap report, vertical/lift links, multi-storey merging, merged graph files.
- **Deliverables**: the above, tests (`test_combine.py`, `--mode combine` argparse, skip-if-absent integration), README section, `output/combined/`.
- **Done when**: `main.py --mode combine` writes one map with the site and three buildings, building-mode and site-mode metrics are unchanged, all tests pass, and PROGRESS.md and the phase commit are done.

## Risks / failure points
- Combine: building and site storeys are not linked (no entrance edges), so the combined map is not a routable graph yet. Three large IFCs (170–190 MB each) make the run take minutes.
- Geometry units or placement mismatch (feet attributes vs metre geometry).
- Wall projections closing doorways; window openings wrongly treated as passable.
- Space polygons may not cover corridors/circulation fully (unbounded areas) → disconnected walkable graph.
- pygeoops centreline on complex polygons with many holes: runtime and spurious branches.
- Folium is geographic; local coordinates must use `CRS.Simple` or a clearly synthetic transform.
- Label-only lift identification may be wrong; must stay flagged.
- Site mode: slabs used as roofs or foundations, and slabs with no `PredefinedType`, may be wrongly walkable; filters must be configurable and exclusions reported.
- Site mode: `IfcCivilElement` is IFC4X3-only; overlapping elements at different elevations; unknown units and georeferencing (report only, never invent coordinates).
