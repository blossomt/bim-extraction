"""IFC geometry -> 2D Shapely geometry for the selected storey.

Coordinates are IfcOpenShell world coordinates in metres (local project frame).
Walls are meshed with opening subtraction disabled (solid); door openings are kept as separate
footprints so later phases can decide explicitly which openings make a wall passable.
"""

from __future__ import annotations

from collections import Counter
import math

import geopandas as gpd
import ifcopenshell
import ifcopenshell.geom
import numpy as np
import shapely
import heuristics
from shapely.geometry import LineString, MultiPolygon, Polygon

# Categories from Phase 2 records that get a 2D footprint.
FOOTPRINT_CATEGORIES = ["slabs", "spaces", "walls", "obstacles", "openings", "doors", "stairs", "stair_flights", "lifts"]


def gdf(rows: list[dict]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(rows or {"geometry": []}, geometry="geometry", crs=None)


def mesh_settings(subtract_openings: bool = False) -> ifcopenshell.geom.settings:
    s = ifcopenshell.geom.settings()
    s.set("use-world-coords", True)
    s.set("disable-opening-subtractions", not subtract_openings)
    return s


def iterate_meshes(model: ifcopenshell.file, elements: list, num_threads: int,
                   subtract_openings: bool = False) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """{GlobalId: (verts (n,3) metres, faces (m,3))}. Elements without output are simply absent."""
    meshes: dict = {}
    if not elements:
        return meshes
    it = ifcopenshell.geom.iterator(mesh_settings(subtract_openings), model, num_threads, include=elements)
    if not it.initialize():
        return meshes
    while True:
        shape = it.get()
        verts = np.asarray(shape.geometry.verts, dtype=float).reshape(-1, 3)
        faces = np.asarray(shape.geometry.faces, dtype=int).reshape(-1, 3)
        meshes[shape.guid] = (verts, faces)
        if not it.next():
            break
    return meshes


def polygonal_part(geom) -> Polygon | MultiPolygon:
    """Keep only polygonal parts (make_valid/union can return mixed collections)."""
    if geom is None or geom.is_empty:
        return Polygon()
    if isinstance(geom, (Polygon, MultiPolygon)):
        return geom
    parts = [g for g in getattr(geom, "geoms", []) if isinstance(g, (Polygon, MultiPolygon))]
    return shapely.union_all(parts) if parts else Polygon()


def mesh_footprint(verts: np.ndarray, faces: np.ndarray, grid_size: float) -> Polygon | MultiPolygon:
    """XY projection of a triangle mesh: union of non-degenerate projected triangles."""
    if len(faces) == 0:
        return Polygon()
    tri = verts[faces][:, :, :2]
    area = 0.5 * np.abs(
        (tri[:, 1, 0] - tri[:, 0, 0]) * (tri[:, 2, 1] - tri[:, 0, 1])
        - (tri[:, 2, 0] - tri[:, 0, 0]) * (tri[:, 1, 1] - tri[:, 0, 1])
    )
    tri = tri[area > 1e-10]
    if len(tri) == 0:
        return Polygon()
    polys = shapely.polygons(np.concatenate([tri, tri[:, :1]], axis=1))
    return polygonal_part(shapely.union_all(polys, grid_size=grid_size))


def door_axis(footprint) -> LineString | None:
    """Line along the long side of the door footprint's minimum rotated rectangle, through its centre."""
    if footprint.is_empty:
        return None
    rect = footprint.minimum_rotated_rectangle
    if not isinstance(rect, Polygon):
        return None
    c = np.asarray(rect.exterior.coords)[:4]
    edges = [(c[i], c[(i + 1) % 4]) for i in range(4)]
    lengths = [np.linalg.norm(b - a) for a, b in edges]
    i = int(np.argmin(lengths))
    short_a, short_b = edges[i], edges[(i + 2) % 4]
    return LineString([(short_a[0] + short_a[1]) / 2, (short_b[0] + short_b[1]) / 2])


_INFO = {
    "walls": lambda r: f"classification={r['classification']}; openings={len(r['openings'])}",
    "openings": lambda r: f"filling={r['filling_kind']}; host={(r['host'] or {}).get('name')}",
    "doors": lambda r: f"host_status={r['host_relationship_status']}; width_m={r['overall_width_m']}",
    "spaces": lambda r: f"long_name={r['long_name']}",
    "obstacles": lambda r: f"obstacle={r['obstacle_category']}",
    "lifts": lambda r: (f"{r['identification']}; role={r['role']}; access_candidate={r['is_access_point_candidate']}; "
                        f"placement_outside_storey={r['placement_z_outside_storey']}"),
    "slabs": lambda r: f"predefined={r['predefined_type']}; floor_candidate={r['is_floor_candidate']}",
    "stairs": lambda r: f"parent_stair={(r['parent_stair'] or {}).get('name')}",
}


def _properties_text(rec: dict, limit: int = 12) -> str:
    """Standard Pset_* values flattened for map popups."""
    items = [f"{p}.{k}={v}" for p, props in rec.get("psets", {}).items() if p.startswith("Pset_")
             for k, v in props.items() if v not in (None, "")]
    return "; ".join(items[:limit]) + (" …" if len(items) > limit else "")


def _element_footprint(entity, own, part_meshes: list, walking_z: float, cfg) -> tuple[Polygon | MultiPolygon, float | None, float | None, str, int]:
    """(footprint, z_min, z_max, status, parts at walking height) from the element's own mesh and its parts' meshes."""
    # Parts above/below walking height (e.g. transoms over doors) are not walking obstacles.
    walking_parts = [(v, f) for v, f in part_meshes if v[:, 2].min() <= walking_z <= v[:, 2].max()]
    own_meshes = [own] if own is not None else []
    sources = own_meshes + part_meshes
    if not sources:
        return Polygon(), None, None, "no_representation" if getattr(entity, "Representation", None) is None else "no_geometry_output", 0
    footprint = polygonal_part(shapely.union_all(
        [mesh_footprint(v, f, heuristics.GEOMETRY_GRID_SIZE_M) for v, f in own_meshes + walking_parts],
        grid_size=heuristics.GEOMETRY_GRID_SIZE_M,
    ))
    z = np.concatenate([v[:, 2] for v, _ in sources])
    status = "ok" if own is not None else "ok_from_parts"
    if footprint.is_empty:
        status = "no_parts_at_walking_height" if part_meshes and not walking_parts and own is None else "empty_footprint"
    return footprint, float(z.min()), float(z.max()), status, len(walking_parts)


def extract_geometry(model: ifcopenshell.file, extracted: dict, storey_elevation_m: float, cfg) -> dict:
    """Build per-category GeoDataFrames (footprints) plus door points and a summary."""
    walking_z = storey_elevation_m + cfg.WALKING_HEIGHT_M
    records = {c: extracted["elements"].get(c, []) for c in FOOTPRINT_CATEGORIES}

    entities, parts_of = {}, {}
    for recs in records.values():
        for rec in recs:
            e = model.by_guid(rec["global_id"])
            entities[rec["global_id"]] = e
            if rec["entity"] == "IfcCurtainWall":  # Revit curtain-wall geometry lives in aggregated plates/members
                parts_of[rec["global_id"]] = [p for rel in e.IsDecomposedBy or () for p in rel.RelatedObjects]
    to_mesh = list(entities.values()) + [p for parts in parts_of.values() for p in parts]
    meshes = iterate_meshes(model, to_mesh, heuristics.GEOMETRY_THREADS)

    frames, status_counts, repairs = {}, {}, []
    door_points, width_checks = [], []
    for category, recs in records.items():
        rows = []
        for rec in recs:
            gid = rec["global_id"]
            part_meshes = [meshes[p.GlobalId] for p in parts_of.get(gid, []) if p.GlobalId in meshes]
            footprint, z_min, z_max, status, n_walking_parts = _element_footprint(
                entities[gid], meshes.get(gid), part_meshes, walking_z, cfg)
            if not footprint.is_empty and not footprint.is_valid:
                before = footprint.area
                footprint = polygonal_part(shapely.make_valid(footprint))
                repairs.append({"global_id": gid, "category": category, "area_before": before, "area_after": footprint.area})
            rows.append({
                "category": category,
                "global_id": gid,
                "entity": rec["entity"],
                "name": rec["name"],
                "storey": rec["storey_name"],
                "status": status,
                "z_min": z_min,
                "z_max": z_max,
                "covers_walking_height": None if z_min is None else bool(z_min <= walking_z <= z_max),
                "area_m2": round(footprint.area, 4),
                "info": _INFO.get(category, lambda r: "")(rec) + (
                    f"; parts_meshed={len(part_meshes)}/{len(parts_of[gid])}; parts_at_walking_height={n_walking_parts}"
                    if gid in parts_of else ""),
                "properties": _properties_text(rec),
                "geometry": footprint,
            })
            if category == "doors" and not footprint.is_empty:
                axis = door_axis(footprint)
                door_points.append({"global_id": gid, "name": rec["name"], "geometry": footprint.centroid})
                if axis is not None and rec["overall_width_m"]:
                    width_checks.append((gid, axis.length - rec["overall_width_m"]))
        frames[category] = gdf(rows)
        status_counts[category] = dict(Counter(r["status"] for r in rows))

    frames["door_points"] = gdf(door_points)

    non_empty = [f for f in frames.values() if len(f) and not f.geometry.is_empty.all()]
    bounds = shapely.union_all([shapely.box(*f.total_bounds) for f in non_empty]).bounds if non_empty else None
    diffs = np.asarray([d for _, d in width_checks])
    median = float(np.median(diffs)) if len(diffs) else None
    summary = {
        "coordinate_frame": "IfcOpenShell world XY, metres (local project coordinates)",
        "walking_height_z_m": walking_z,
        "status_by_category": status_counts,
        "not_covering_walking_height": {
            c: int((f["covers_walking_height"] == False).sum()) for c, f in frames.items() if "covers_walking_height" in f  # noqa: E712
        },
        "geometry_repairs": repairs,
        "door_width_check": {  # footprint axis includes frame/trim, so compare against the typical offset
            "compared": int(len(diffs)),
            "median_axis_minus_overall_width_m": median,
            "offset_counts_m": dict(Counter(round(float(d), 2) for d in diffs).most_common()),
            "outliers": [
                {"global_id": gid, "diff_m": round(float(d), 3)}
                for gid, d in width_checks if abs(d - median) > heuristics.DOOR_WIDTH_CHECK_TOLERANCE_M
            ],
        },
        "bounds_xy_m": list(bounds) if bounds else None,
    }
    return {"frames": frames, "summary": summary}


def collect_display_meshes(model: ifcopenshell.file, extracted: dict, categories: list[str]) -> dict:
    """3D display meshes (openings subtracted) per category; elements without own geometry use their parts."""
    items = []  # (category, record, element)
    for category in categories:
        for rec in extracted["elements"].get(category, []):
            items.append((category, rec, model.by_guid(rec["global_id"])))
    parts_of = {rec["global_id"]: [p for rel in e.IsDecomposedBy or () for p in rel.RelatedObjects
                                   if p.is_a() != "IfcRailing"] for _, rec, e in items}
    to_mesh = [e for _, _, e in items] + [p for parts in parts_of.values() for p in parts]
    meshes = iterate_meshes(model, to_mesh, heuristics.GEOMETRY_THREADS, subtract_openings=True)

    out: dict[str, list] = {}
    drawn: set[str] = set()
    for category, rec, e in items:
        gid = rec["global_id"]
        group = rec["entity"] if category == "obstacles" else category
        sources = [(gid, e)] if gid in meshes else [(p.GlobalId, p) for p in parts_of[gid] if p.GlobalId in meshes]
        for sgid, src in sources:
            if sgid in drawn:
                continue
            drawn.add(sgid)
            verts, faces = meshes[sgid]
            out.setdefault(group, []).append({
                "global_id": sgid, "name": getattr(src, "Name", None), "entity": src.is_a(),
                "parent_global_id": gid if sgid != gid else None, "verts": verts, "faces": faces,
            })
    return out


# --- Phase 4: floor footprint and walkable polygons ----------------------------------------


def _active(gdf: gpd.GeoDataFrame, any_height: bool = False) -> gpd.GeoDataFrame:
    """Rows with geometry that span walking height (or any rows with geometry when `any_height`)."""
    if len(gdf) == 0 or "covers_walking_height" not in gdf:
        return gdf.iloc[0:0]
    if any_height:
        return gdf[gdf["covers_walking_height"].notna() & ~gdf.geometry.is_empty]
    return gdf[(gdf["covers_walking_height"] == True) & ~gdf.geometry.is_empty]  # noqa: E712


def fill_outer_rings(geom) -> Polygon | MultiPolygon:
    return polygonal_part(shapely.union_all([Polygon(p.exterior) for p in shapely.get_parts(polygonal_part(geom))]))


def clean_polygons(geom, min_area: float, min_mean_width: float = 0.0) -> tuple[Polygon | MultiPolygon, dict]:
    """make_valid if needed, keep polygonal parts, drop tiny or very thin components. Returns geometry + log."""
    repaired = not geom.is_valid
    if repaired:
        geom = shapely.make_valid(geom)
    parts = list(shapely.get_parts(polygonal_part(geom)))
    small = [p for p in parts if p.area < min_area]
    thin = [p for p in parts if p.area >= min_area and 2 * p.area / p.length < min_mean_width]
    keep = [p for p in parts if p.area >= min_area and 2 * p.area / p.length >= min_mean_width]
    log = {
        "repaired": repaired,
        "slivers_removed": len(small),
        "sliver_area_m2": round(sum(p.area for p in small), 4),
        "thin_removed": len(thin),
        "thin_area_m2": round(sum(p.area for p in thin), 4),
    }
    return (shapely.union_all(keep) if keep else Polygon()), log


def _components_frame(geom) -> gpd.GeoDataFrame:
    parts = sorted(shapely.get_parts(geom), key=lambda p: -p.area) if not geom.is_empty else []
    return gdf([{"component_id": f"W{i:03d}", "area_m2": round(p.area, 3), "holes": len(p.interiors), "geometry": p}
                for i, p in enumerate(parts)])


def rough_polygon(geom, min_hole_area: float, simplify_m: float) -> Polygon | MultiPolygon:
    """Routing-grade polygon: fill holes under `min_hole_area` m2 and simplify the boundary by `simplify_m`."""
    parts = [Polygon(p.exterior, [r for r in p.interiors if Polygon(r).area >= min_hole_area])
             for p in shapely.get_parts(polygonal_part(geom))]
    if not parts:
        return Polygon()
    rough = polygonal_part(shapely.union_all([p.simplify(simplify_m, preserve_topology=True) for p in parts]))
    return rough if not rough.is_empty else geom


def _z_bands(rows: list[dict], band_m: float) -> list[int]:
    """Band index per row: rows sorted by z_min start a new band when z_min exceeds the band's first z_min by band_m."""
    order = sorted(range(len(rows)), key=lambda i: rows[i]["z_min_m"])
    band_of, band, start = {}, -1, None
    for i in order:
        if start is None or rows[i]["z_min_m"] - start > band_m:
            band, start = band + 1, rows[i]["z_min_m"]
        band_of[i] = band
    return [band_of[i] for i in range(len(rows))]


def extract_site_geometry(model: ifcopenshell.file, extracted: dict, cfg) -> dict:
    """Site-plan mode: full XY projection (no walking-height cut) of the included elements, unioned per Z band.

    Elements are banded by lowest point (heuristics.SITE_Z_BAND_M) so surfaces stacked in plan (bridge over road) stay
    separate; overlaps between bands are reported. Meshes include opening subtraction (voids are not walkable).
    """
    if not math.isfinite(cfg.SITE_BUFFER_M) or cfg.SITE_BUFFER_M < 0:
        raise ValueError("SITE_BUFFER_M must be a finite non-negative distance in metres")
    included = [r for r in extracted["elements"] if r["included"]]
    entities = {r["global_id"]: model.by_guid(r["global_id"]) for r in included}
    part_ids = {gid for r in included for gid in r["parts"]}
    meshes = iterate_meshes(model, [model.by_guid(g) for g in list(entities) + sorted(part_ids)],
                            heuristics.GEOMETRY_THREADS, subtract_openings=True)
    rows, status_counts = [], Counter()
    for r in included:
        sources = [meshes[g] for g in [r["global_id"], *r["parts"]] if g in meshes]
        status = "ok" if sources else ("no_representation" if getattr(entities[r["global_id"]], "Representation", None) is None
                                       and not r["parts"] else "no_geometry_output")
        footprint = polygonal_part(shapely.union_all(
            [mesh_footprint(v, f, heuristics.GEOMETRY_GRID_SIZE_M) for v, f in sources], grid_size=heuristics.GEOMETRY_GRID_SIZE_M,
        )) if sources else Polygon()
        if sources and footprint.is_empty:
            status = "empty_footprint"
        status_counts[status] += 1
        z = np.concatenate([v[:, 2] for v, _ in sources]) if sources else None
        rows.append({
            "global_id": r["global_id"], "name": r["name"], "entity": r["entity"], "category": "site_elements",
            "info": f"predefined={r['predefined_type']}", "status": status,
            "z_min_m": round(float(z.min()), 3) if z is not None else None,
            "z_max_m": round(float(z.max()), 3) if z is not None else None, "geometry": footprint,
        })
    usable = [r for r in rows if not r["geometry"].is_empty]
    for r, band in zip(usable, _z_bands(usable, heuristics.SITE_Z_BAND_M)):
        r["band"] = band
    elements = gdf(rows)

    bands, band_rows, repaired = {}, [], {}
    for band in sorted({r["band"] for r in usable}):
        members = [r for r in usable if r["band"] == band]
        originals = [r["geometry"] for r in members]
        unbuffered = shapely.union_all(originals, grid_size=heuristics.GEOMETRY_GRID_SIZE_M)
        expanded = [p.buffer(cfg.SITE_BUFFER_M) for p in originals] if cfg.SITE_BUFFER_M else originals
        union = shapely.union_all(expanded, grid_size=heuristics.GEOMETRY_GRID_SIZE_M)
        clean, log = clean_polygons(union, cfg.MIN_COMPONENT_AREA_M2, heuristics.MIN_COMPONENT_MEAN_WIDTH_M)
        rough = rough_polygon(clean, heuristics.SITE_FILL_HOLES_BELOW_M2, heuristics.SITE_SIMPLIFY_M)
        log["holes_filled"] = sum(len(p.interiors) for p in shapely.get_parts(clean)) - sum(len(p.interiors) for p in shapely.get_parts(rough))
        log["area_added_m2"] = round(rough.area - clean.area, 3)
        log["buffer_area_added_m2"] = round(union.area - unbuffered.area, 3)
        bands[band] = rough
        repaired[f"B{band}"] = log
        band_rows.append({"band": f"B{band}", "elements": len(members), "area_m2": round(clean.area, 3),
                          "z_min_m": min(r["z_min_m"] for r in members), "z_max_m": max(r["z_max_m"] for r in members)})
    overlaps = []
    for i in bands:
        for j in bands:
            area = bands[i].intersection(bands[j]).area if i < j else 0.0
            if area >= heuristics.SITE_OVERLAP_MIN_AREA_M2:
                overlaps.append({"bands": [f"B{i}", f"B{j}"], "area_m2": round(area, 3)})
    components = gdf([
        {"component_id": f"B{band}.W{k:03d}", "band": f"B{band}", "area_m2": round(p.area, 3), "holes": len(p.interiors), "geometry": p}
        for band, geom in bands.items()
        for k, p in enumerate(sorted(shapely.get_parts(geom), key=lambda p: -p.area) if not geom.is_empty else [])
    ])
    all_geoms = [g for g in elements.geometry if not g.is_empty] + [g for g in bands.values() if not g.is_empty]
    bounds = [round(float(v), 3) for v in shapely.union_all(all_geoms).bounds] if all_geoms else None
    return {"frames": {"site_elements": elements, "walkable": components}, "summary": {
        "geometry_status": dict(status_counts), "buffer_m": cfg.SITE_BUFFER_M,
        "bands": band_rows, "band_overlaps": overlaps, "clean_log": repaired,
        "walkable": {**_polygon_stats(shapely.union_all(list(bands.values())) if bands else Polygon())},
        "bounds_xy_m": bounds,
        "no_geometry": [r["global_id"] for r in rows if r["status"] != "ok"],
    }}


def _polygon_stats(geom) -> dict:
    parts = list(shapely.get_parts(geom)) if not geom.is_empty else []
    return {"area_m2": round(geom.area, 3), "components": len(parts), "holes": sum(len(p.interiors) for p in parts)}


def _floor_footprint(walls, envelope_obstacles, frames: dict, extracted: dict, cfg) -> dict:
    """Wall/curtain-wall/column envelope (gaps closed, outer rings filled) unioned with floor slabs."""
    grid = heuristics.GEOMETRY_GRID_SIZE_M
    # Walls plus curtain walls and columns spanning walking height (facade walls often stop at columns).
    envelope = shapely.union_all(list(walls.geometry) + list(envelope_obstacles.geometry), grid_size=grid)
    c = cfg.ENVELOPE_CLOSING_M
    closed = envelope.buffer(c, join_style="mitre").buffer(-c, join_style="mitre") if c > 0 and not envelope.is_empty else envelope
    wall_fill = fill_outer_rings(closed)
    # Union with FLOOR/BASESLAB slabs: open levels (void decks, car parks) have floor slabs but no enclosing walls.
    floor_ids = {s["global_id"] for s in extracted["elements"]["slabs"] if s["is_floor_candidate"]}
    slabs = frames["slabs"]
    slab_geoms = [g for gid, g in zip(slabs.get("global_id", []), slabs.geometry) if gid in floor_ids and not g.is_empty]
    slab_fill = polygonal_part(shapely.union_all(slab_geoms, grid_size=grid)) if slab_geoms else Polygon()
    footprint = polygonal_part(shapely.union_all([wall_fill, slab_fill], grid_size=grid))
    source = {(True, True): "wall_envelope_and_floor_slabs", (True, False): "derived_from_wall_envelope",
              (False, True): "floor_slabs", (False, False): "unavailable"}[(not wall_fill.is_empty, not slab_fill.is_empty)]
    reason = "No wall/curtain-wall/column envelope spanning walking height and no FLOOR/BASESLAB slabs." if footprint.is_empty else None
    return {"footprint": footprint, "wall_fill": wall_fill, "slab_fill": slab_fill, "slab_count": len(slab_geoms),
            "source": source, "reason": reason}


def _door_cuts(frames: dict, extracted: dict, any_height: bool, cfg) -> tuple[list[dict], dict[str, list], list[dict]]:
    """Door cuts: only explicit door-filled openings (host via IfcRelVoidsElement) and doors aggregated in curtain walls.

    Returns (cut rows, cuts per host element, doors without a cut).
    """
    opening_recs = {o["global_id"]: o for o in extracted["elements"]["openings"]}
    active_openings = _active(frames["openings"], any_height)
    opening_geom = dict(zip(active_openings["global_id"], active_openings.geometry)) if len(active_openings) else {}
    door_frame = frames["doors"]
    door_geom = dict(zip(door_frame["global_id"], door_frame.geometry)) if len(door_frame) else {}
    cuts_by_host: dict[str, list] = {}
    cut_rows, uncut = [], []
    for door in extracted["elements"]["doors"]:
        gid, cut, host, kind = door["global_id"], None, None, None
        if door["opening"] and door["host_element"]:
            op = opening_recs.get(door["opening"]["global_id"])
            if op and op["filling_kind"] == "door" and op["global_id"] in opening_geom:
                cut, host, kind = opening_geom[op["global_id"]], door["host_element"]["global_id"], "door_filled_opening"
            else:
                uncut.append({"global_id": gid, "reason": "opening has no geometry spanning walking height"})
        elif (heuristics.CUT_CURTAIN_WALL_DOORS and door["aggregated_in"] and door["aggregated_in"]["entity"] == "IfcCurtainWall"
              and gid in door_geom and not door_geom[gid].is_empty):
            cut, host, kind = door_geom[gid], door["aggregated_in"]["global_id"], "door_in_curtain_wall"
        else:
            uncut.append({"global_id": gid, "reason": door["host_relationship_status"]})
        if cut is not None:
            cuts_by_host.setdefault(host, []).append(cut)
            cut_rows.append({"door_global_id": gid, "door_name": door["name"], "host_global_id": host, "cut_kind": kind, "geometry": cut})
    return cut_rows, cuts_by_host, uncut


def _blocked_doorways(cut_rows: list[dict], footprint, aware_obstacles, obstacle_rows: list, cfg) -> list[dict]:
    """Doorways that stay blocked in the opening-aware result (e.g. another, overlapping element not voided by the opening)."""
    blocked = []
    for row in cut_rows:
        inside = row["geometry"].intersection(footprint)
        if inside.area <= 0:
            blocked.append({"door_global_id": row["door_global_id"], "reason": "cut outside footprint"})
            continue
        frac = inside.intersection(aware_obstacles).area / inside.area
        if frac > heuristics.DOORWAY_BLOCKED_FRACTION:
            blockers = [gid for gid, g in obstacle_rows if gid != row["host_global_id"] and g.intersection(inside).area > 1e-4]
            blocked.append({"door_global_id": row["door_global_id"], "covered_fraction": round(frac, 3), "blocking_elements": blockers})
    return blocked


def _excluded_count(gdf: gpd.GeoDataFrame, any_height: bool) -> int:
    """Elements with geometry that are not active (do not span walking height)."""
    return int((~gdf.geometry.is_empty).sum()) - len(_active(gdf, any_height))


def build_floor_plan(frames: dict, extracted: dict, cfg) -> dict:
    """Footprint = wall envelope ∪ floor slabs; subtract obstacles with host-specific door cuts."""
    grid = heuristics.GEOMETRY_GRID_SIZE_M
    any_height = cfg.WALLS_BLOCK_AT_ANY_HEIGHT
    walls = _active(frames["walls"], any_height)
    obstacles = _active(frames["obstacles"])
    envelope_obstacles = obstacles[obstacles["entity"].isin(heuristics.ENVELOPE_OBSTACLE_ENTITIES)] if len(obstacles) else obstacles

    fp = _floor_footprint(walls, envelope_obstacles, frames, extracted, cfg)
    footprint, wall_fill, slab_fill = fp["footprint"], fp["wall_fill"], fp["slab_fill"]
    cut_rows, cuts_by_host, uncut = _door_cuts(frames, extracted, any_height, cfg)

    # Each host is cut only by its own door openings.
    obstacle_rows = _id_geoms(walls, obstacles)
    aware_parts = [
        g.difference(shapely.union_all(cuts_by_host[gid])) if gid in cuts_by_host else g for gid, g in obstacle_rows
    ]
    aware_obstacles = shapely.union_all(aware_parts, grid_size=grid)

    raw = footprint.difference(aware_obstacles, grid_size=grid) if not footprint.is_empty else Polygon()
    walkable, log = clean_polygons(raw, cfg.MIN_COMPONENT_AREA_M2, heuristics.MIN_COMPONENT_MEAN_WIDTH_M)
    blocked = _blocked_doorways(cut_rows, footprint, aware_obstacles, obstacle_rows, cfg)

    spaces = frames["spaces"]
    spaces_union = shapely.union_all([g for g in spaces.geometry if not g.is_empty]) if len(spaces) else Polygon()
    not_active = {name: _excluded_count(frames[name], any_height and name != "obstacles")
                  for name in ("walls", "obstacles", "openings") if len(frames[name])}
    source, fa = fp["source"], footprint.area
    summary = {
        "footprint_source": source,
        "footprint_unavailable_reason": fp["reason"],
        "envelope_closing_m": cfg.ENVELOPE_CLOSING_M,
        "envelope_elements": {"walls": len(walls), **Counter(envelope_obstacles["entity"] if len(envelope_obstacles) else [])},
        "footprint_parts_m2": {
            "wall_envelope": round(wall_fill.area, 3),
            "floor_slabs": round(slab_fill.area, 3),
            "floor_slab_count": fp["slab_count"],
            "slabs_only": round(slab_fill.difference(wall_fill).area, 3),
            "wall_envelope_only": round(wall_fill.difference(slab_fill).area, 3),
        },
        "footprint": _polygon_stats(footprint),
        "walls_block_at_any_height": any_height,
        "obstacles_used": {"walls": len(walls), "obstacles": len(obstacles)},
        "excluded_not_spanning_walking_height": not_active,
        "door_cuts": dict(Counter(r["cut_kind"] for r in cut_rows)),
        "doors_without_cut": uncut,
        "doorways_still_blocked": blocked,
        "walkable": {
            **_polygon_stats(walkable), **log,
            "area_lost_vs_footprint_m2": round(fa - walkable.area, 3),
            "area_lost_pct": round(100 * (fa - walkable.area) / fa, 2) if fa else None,
        },
        "spaces_comparison": {
            "spaces_area_m2": round(spaces_union.area, 3),
            "spaces_area_outside_footprint_m2": round(spaces_union.difference(footprint).area, 3) if not footprint.is_empty else None,
            "footprint_area_not_in_spaces_m2": round(footprint.difference(spaces_union).area, 3) if not footprint.is_empty else None,
        },
    }
    out_frames = {
        "footprint": gpd.GeoDataFrame([{"source": source, "area_m2": round(fa, 3), "geometry": footprint}], geometry="geometry", crs=None),
        "door_cuts": gdf(cut_rows),
        "walkable": _components_frame(walkable),
    }
    return {"frames": out_frames, "geometries": {"footprint": footprint, "walkable": walkable}, "summary": summary}


def _id_geoms(*frames) -> list[tuple[str, object]]:
    return [(gid, g) for f in frames if len(f) for gid, g in zip(f["global_id"], f.geometry)]
