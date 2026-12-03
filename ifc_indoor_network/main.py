"""IFC indoor walking network prototype - command-line entry point.

Phase 1: model inspection, storey inventory and storey selection.
Phase 2: semantic element extraction for the selected storey.
Phase 3: 2D geometry extraction and a minimal local-coordinate map.
Phase 4: floor footprint (wall envelope and floor slabs) and opening-aware walkable area.
Phase 5: walking network — walkable area split at door cuts; room centre nodes; pygeoops corridor centrelines.
Phase 6: door and lift connectors.
Phase 9: optional Plotly 3D view.
Phase 13: --mode site, whole-model precinct site plan (ramps, civil elements) with centrelines.
Phase 14: --mode combine, one map with the site network and one storey per building model (no links between them).
"""

from __future__ import annotations

import argparse
import gc
import json
import sys
import time
from pathlib import Path

import combine
import combine_config
import config
import geometry_processing
import heuristics
import ifc_reader
import network_generation
import visualisation


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ifc", type=Path, default=None, help="Path to the IFC file (required except with --mode combine)")
    p.add_argument("--mode", choices=["building", "site", "combine"], default="building",
                   help="building: one storey of a building (default); site: whole precinct site-plan model, no storeys; "
                        "combine: site + one storey per building, models listed in combine_config.py")
    p.add_argument("--storey", default=None, help=f"IfcBuildingStorey.Name (exact, then case-insensitive); building mode, default {config.TARGET_STOREY!r}")
    p.add_argument("--storey-id", default=None, help="IfcBuildingStorey GlobalId; overrides --storey (building mode)")
    p.add_argument("--list-storeys", action="store_true", help="Print the inventory and storeys, then exit (building mode)")
    p.add_argument("--output-dir", type=Path, default=config.OUTPUT_DIR)
    p.add_argument("--no-3d", action="store_true", help="Skip the optional building-mode Plotly 3D view")
    p.add_argument("--sla-basemap", action="store_true",
                   help="Combined mode only: use SVY21 / EPSG:3414 world XY on online SLA OneMap Grey")
    args = p.parse_args(argv)
    if args.sla_basemap and args.mode != "combine":
        p.error("--sla-basemap requires --mode combine and world XY in SVY21 / EPSG:3414")
    if args.mode == "combine":
        used = [flag for flag, value in (("--ifc", args.ifc), ("--storey", args.storey), ("--storey-id", args.storey_id),
                                         ("--list-storeys", args.list_storeys)) if value]
        if used:
            p.error(f"{', '.join(used)} cannot be used with --mode combine (models and storeys come from COMBINE_* in config.py)")
    elif args.ifc is None:
        p.error("the following arguments are required: --ifc")
    elif args.mode == "site":
        used = [flag for flag, value in (("--storey", args.storey), ("--storey-id", args.storey_id),
                                         ("--list-storeys", args.list_storeys)) if value]
        if used:
            p.error(f"{', '.join(used)} cannot be used with --mode site (the whole model is processed, no storey is selected)")
    args.storey = args.storey or config.TARGET_STOREY
    return args


def _fmt(value, digits: int = 2) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def print_inventory(inv: dict) -> None:
    unit = inv["length_unit"]
    print(f"Schema: {inv['schema']}   Length unit: {unit['name']} (x{unit['scale_to_metre']} -> m)")
    for b in inv["buildings"]:
        print(f"Building: {b['name']!r} {b['global_id']}")

    print("\nStoreys (sorted by elevation):")
    cats = [c for c in inv["entity_counts"] if inv["entity_counts"][c] is not None]
    short = {c: c.replace("Ifc", "") for c in cats}
    header = f"  {'Name':<12} {'GlobalId':<24} {'Elev(raw)':>9} {'Elev(m)':>8}  " + " ".join(f"{short[c]:>8.8}" for c in cats)
    print(header)
    for s in inv["storeys"]:
        counts = s["element_counts"]
        cells = " ".join(f"{sum(counts.get(c, {}).values()):>8}" for c in cats)
        print(f"  {str(s['name']):<12} {s['global_id']:<24} {_fmt(s['elevation_raw']):>9} {_fmt(s['elevation_m']):>8}  {cells}")
    unassigned = inv["unassigned_element_counts"]
    cells = " ".join(f"{sum(unassigned.get(c, {}).values()):>8}" for c in cats)
    print(f"  {'UNASSIGNED':<12} {'':<24} {'':>9} {'':>8}  {cells}")
    totals = " ".join(f"{inv['entity_counts'][c]:>8}" for c in cats)
    print(f"  {'TOTAL':<12} {'':<24} {'':>9} {'':>8}  {totals}")
    missing = [c for c, v in inv["entity_counts"].items() if v is None]
    if missing:
        print(f"  Not in schema {inv['schema']}: {', '.join(missing)}")
    print("  (IfcWall includes IfcWallStandardCase.)")

    print("\nStorey membership paths (explicit relationships followed):")
    for path, n in inv["membership_paths"].items():
        print(f"  {n:>6}  {path}")
    ua = inv["unassigned"]
    print(f"Elements without a resolvable storey: {ua['count']}  {ua['by_entity'] or ''}")

    print(f"\nWall Pset_WallCommon.IsExternal: {inv['wall_is_external']}")
    slab = inv["labels"].get("IfcSlab")
    if slab:
        print(f"Slab predefined types: {slab['predefined_types']}")
    lifts = inv["lifts"]
    print(
        f"Lifts: {len(lifts['explicit_transport_elements'])} IfcTransportElement; "
        f"{len(lifts['label_candidates'])} label-only candidates by ObjectType {lifts['label_candidates_by_object_type']}"
    )
    geo = inv["georeferencing"]
    print(f"Georeferencing: IfcMapConversion={geo['ifc_map_conversion_count']}; sites={geo['sites']}")


def print_selected(storey: ifc_reader.StoreyInfo, inv: dict) -> None:
    print(f"\nSelected storey: {storey.name!r}  GlobalId {storey.global_id}")
    print(f"  Elevation {_fmt(storey.elevation_m)} m; placement Z {_fmt(storey.placement_z_m)} m "
          f"(world Z used for walking height: {_fmt(storey.world_z_m)} m)")


INVENTORY_CATEGORY_FOR = {
    "walls": "IfcWall", "slabs": "IfcSlab", "spaces": "IfcSpace", "doors": "IfcDoor",
    "openings": "IfcOpeningElement", "stairs": "IfcStair", "stair_flights": "IfcStairFlight",
}


def cross_check_inventory(extracted: dict, inv: dict) -> list[str]:
    """Count mismatches between extracted records and the Phase 1 inventory for the selected storey."""
    counts = extracted["summary"]["counts"]
    storey_counts = next(st["element_counts"] for st in inv["storeys"] if st["global_id"] == extracted["storey"]["global_id"])
    return [f"{name}: extracted {counts[name]} vs inventory {sum(storey_counts.get(cat, {}).values())}"
            for name, cat in INVENTORY_CATEGORY_FOR.items() if sum(storey_counts.get(cat, {}).values()) != counts[name]]


def compute_storey_network(model, membership, selected: ifc_reader.StoreyInfo, storeys: list, inv: dict) -> dict:
    """Phases 2-6 for one storey. Returns extracted, geom, plan, network and conn (nothing is written)."""
    print_selected(selected, inv)
    extracted = ifc_reader.extract_storey_elements(model, membership, selected, storeys, config)
    mismatches = extracted["summary"]["inventory_mismatches"] = cross_check_inventory(extracted, inv)
    print(f"Extracted {extracted['summary']['counts']}; cross-check vs inventory: {'OK' if not mismatches else mismatches}")

    t_geom = time.time()
    geom = geometry_processing.extract_geometry(model, extracted, selected.world_z_m, config)
    print(f"\nGeometry extracted in {time.time() - t_geom:.1f}s")
    plan = geometry_processing.build_floor_plan(geom["frames"], extracted, config)
    fp, walk = plan["summary"]["footprint"], plan["summary"]["walkable"]
    print(f"Floor plan: footprint {fp['area_m2']} m2 ({plan['summary']['footprint_source']}), walkable {walk['area_m2']} m2, "
          f"{plan['summary']['door_cuts']} door cuts")
    network = network_generation.build_network(plan["frames"]["walkable"], plan["frames"]["door_cuts"], config)
    ns = network["summary"]
    print(f"Network in {ns['runtime_s']}s: regions {ns['regions']}, {ns['room_nodes']} room nodes, "
          f"{ns['centreline_components']} centreline components ({ns['centreline_length_m']} m)")
    labels = network_generation.label_regions(network["regions"], geom["frames"]["spaces"], extracted["elements"]["spaces"])
    for key in ("regions", "room_nodes"):
        if len(network[key]):
            network[key]["ifc_space"] = network[key]["region_id"].map(labels).fillna("—")
    conn = network_generation.build_connectors(
        network, geom["frames"]["door_points"], geom["frames"]["lifts"], extracted["elements"]["lifts"], config
    )
    cs = conn["summary"]
    print(f"Connectors: doors {cs['doors_by_connection_status']}; lifts {cs['lifts']['by_connection_status']}; "
          f"{cs['network_components']} network components, largest holds {cs['largest_component_doors']} of "
          f"{cs['connected_doors']} connected doors; {len(cs['connectors_too_long'])} too long")
    return {"extracted": extracted, "geom": geom, "plan": plan, "network": network, "conn": conn}


def storey_map_frames(r: dict) -> dict:
    """Frames drawn on the storey map (also used by the combined map)."""
    net_frames = {f"net_{k}": v for k, v in {**r["network"], **r["conn"]}.items() if k not in ("summary", "walkable")}
    return {**r["geom"]["frames"], **r["plan"]["frames"], **net_frames}


def run_storey_pipeline(model, membership, selected: ifc_reader.StoreyInfo, storeys: list, inv: dict,
                        args: argparse.Namespace, t0: float) -> None:
    """Phases 2-7 and 9 for one storey; writes summary.json, floor_plan.html and (unless --no-3d) floor_plan_3d.html."""
    r = compute_storey_network(model, membership, selected, storeys, inv)
    extracted, geom, plan, network, conn = r["extracted"], r["geom"], r["plan"], r["network"], r["conn"]
    summary_path = args.output_dir / "summary.json"
    summary_path.write_text(json.dumps({
        "extraction": extracted["summary"], "geometry": geom["summary"], "floor_plan": plan["summary"],
        "network": network["summary"], "connectors": conn["summary"],
    }, indent=2, default=str))
    print(f"Stage summaries written to {summary_path}")
    map_path = visualisation.build_floor_map(
        storey_map_frames(r), args.ifc.name, selected.name, time.time() - t0,
        geom["summary"]["bounds_xy_m"], args.output_dir / "floor_plan.html",
    )
    print(f"Map written to {map_path}")
    if not args.no_3d:
        write_3d_view(model, extracted, network, conn, selected, storeys, args.output_dir)
    print("\nPhases 1-7 and 9 done; consolidated diagnostics report (Phase 8) not implemented yet.")


def compute_site_network(model) -> dict:
    """Phase 13 stages for the whole site model. Returns extracted, geom and network (nothing is written)."""
    extracted = ifc_reader.extract_site_elements(model, config)
    es = extracted["summary"]
    print(f"\nSite elements: {es['included']} included, {es['excluded']} excluded {es['exclusion_reasons'] or ''}; "
          f"by entity {es['counts_by_entity']}"
          + (f"; not in schema {es['schema']}: {es['types_not_in_schema']}" if es["types_not_in_schema"] else ""))
    t_geom = time.time()
    geom = geometry_processing.extract_site_geometry(model, extracted, config)
    gs = geom["summary"]
    print(f"Geometry in {time.time() - t_geom:.1f}s: status {gs['geometry_status']}; {len(gs['bands'])} Z bands, "
          f"walkable {gs['walkable']['area_m2']} m2 in {len(geom['frames']['walkable'])} components; "
          f"{len(gs['band_overlaps'])} band overlaps")
    network = network_generation.build_site_network(geom["frames"]["walkable"], config)
    ns = network["summary"]
    print(f"Network in {ns['runtime_s']}s: {ns['components']} components {ns['status']}, "
          f"{ns['centreline_components']} centreline components ({ns['centreline_length_m']} m)")
    return {"extracted": extracted, "geom": geom, "network": network}


def site_map_frames(r: dict) -> dict:
    """Frames drawn on the site map (also used by the combined map)."""
    return {**r["geom"]["frames"], "net_regions": r["network"]["regions"], "net_centrelines": r["network"]["centrelines"]}


def run_site_pipeline(model, inv: dict, args: argparse.Namespace, t0: float) -> None:
    """Phase 13: whole-model site-plan extraction; writes summary.json and site_plan.html."""
    r = compute_site_network(model)
    es, geom, network = r["extracted"]["summary"], r["geom"], r["network"]
    gs, ns = geom["summary"], network["summary"]
    summary_path = args.output_dir / "summary.json"
    summary_path.write_text(json.dumps({"mode": "site", "extraction": es, "geometry": gs, "network": ns}, indent=2, default=str))
    print(f"Stage summaries written to {summary_path}")
    map_path = visualisation.build_floor_map(
        site_map_frames(r),
        args.ifc.name, "Whole model", time.time() - t0, gs["bounds_xy_m"], args.output_dir / "site_plan.html",
        title="Site walking network (prototype)", scope_label="Scope",
    )
    print(f"Map written to {map_path}")
    print("\nPhase 13 site mode done.")


def write_3d_view(model, extracted: dict, network: dict, conn: dict, selected: ifc_reader.StoreyInfo, storeys: list,
                  output_dir: Path) -> None:
    t3 = time.time()
    meshes = geometry_processing.collect_display_meshes(model, extracted, visualisation.BUILDING_3D_CATEGORIES)
    idx = storeys.index(selected)
    z_clip = storeys[idx + 1].world_z_m if idx + 1 < len(storeys) else None
    path_3d, fig_3d = visualisation.build_3d_view(
        meshes, network, conn, selected.name, selected.world_z_m,
        output_dir / "floor_plan_3d.html", z_clip_m=z_clip,
    )
    if not fig_3d.data:
        print("WARNING: No displayable geometry or walkable regions for the selected storey; "
              "the 3D view contains an empty-result notice.")
    counts = {k: len(v) for k, v in meshes.items()}
    print(f"3D view written to {path_3d} ({time.time() - t3:.1f}s; meshes {counts}; {path_3d.stat().st_size / 1e6:.1f} MB)")


def run_combine_pipeline(args: argparse.Namespace, t0: float) -> int:
    """Phase 14: site network plus one storey network per building on one map (combined_plan.html, summary.json).

    Models are processed one at a time and only their frames and summaries are kept (the files are 170-190 MB each).
    The models share one XY frame, so frames are overlaid as they are; no links between site and buildings are made.
    """
    runs, summaries = [], {}
    sources = [("site", combine_config.COMBINE_SITE_IFC, None)] + [
        (b["name"], b["ifc"], b["storey"]) for b in combine_config.COMBINE_BUILDINGS
    ]
    for name, path, storey_name in sources:
        print(f"\n=== {name}: {path} ===")
        try:
            model = ifc_reader.open_model(path)
            if storey_name is None:
                r = compute_site_network(model)
                frames, bounds = site_map_frames(r), r["geom"]["summary"]["bounds_xy_m"]
                summaries[name] = {"mode": "site", "extraction": r["extracted"]["summary"], "geometry": r["geom"]["summary"],
                                   "network": r["network"]["summary"]}
            else:
                inv, membership = ifc_reader.build_inventory(
                    model, heuristics.INVENTORY_CATEGORIES, config.LIFT_LABEL_KEYWORDS, heuristics.LABEL_SUMMARY_TOP_N)
                storeys = ifc_reader.list_storeys(model)
                selected = ifc_reader.select_storey(storeys, storey_name)
                r = compute_storey_network(model, membership, selected, storeys, inv)
                frames, bounds = storey_map_frames(r), r["geom"]["summary"]["bounds_xy_m"]
                summaries[name] = {"mode": "building", "storey": selected.name, "extraction": r["extracted"]["summary"],
                                   "geometry": r["geom"]["summary"], "floor_plan": r["plan"]["summary"],
                                   "network": r["network"]["summary"], "connectors": r["conn"]["summary"]}
        except (FileNotFoundError, ifc_reader.StoreySelectionError) as e:
            print(f"\nERROR: {name}: {e}", file=sys.stderr)
            return 2
        runs.append((name, frames, bounds))
        del model, r
        gc.collect()
    by_source, bounds = combine.combine_runs(runs)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = args.output_dir / "summary.json"
    summary = {"mode": "combine", "sources": summaries}
    if args.sla_basemap:
        summary["display_georeferencing"] = {
            "source_crs": "EPSG:3414", "geojson_crs": "EPSG:4326", "map_crs": "EPSG:3857",
            "crs_source": "user-confirmed CORENET X SVY21 convention; not declared in these IFC files",
            "basemap": "SLA OneMap Grey", "requires_internet": True,
            "analysis_coordinates": "IFC world XY in metres (unchanged)",
        }
    summary_path.write_text(json.dumps(summary, indent=2, default=str))
    print(f"\nStage summaries written to {summary_path}")
    scope = "; ".join(f"{b['name']}: {b['storey']}" for b in combine_config.COMBINE_BUILDINGS)
    map_path = visualisation.build_floor_map(
        by_source, ", ".join(Path(p).name for _, p, _ in sources), f"site + {scope}", time.time() - t0, bounds,
        args.output_dir / "combined_plan.html", title="Combined site and building network (prototype)", scope_label="Scope",
        sources=True, note="Site and building networks are overlaid only; no site-to-building links are created yet.",
        sla_basemap=args.sla_basemap,
    )
    print(f"Map written to {map_path}")
    print(f"Done in {time.time() - t0:.0f}s.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    t0 = time.time()
    if args.mode == "combine":
        return run_combine_pipeline(args, t0)
    try:
        model = ifc_reader.open_model(args.ifc)
    except FileNotFoundError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    print(f"Loaded {args.ifc} in {time.time() - t0:.1f}s")

    inv, membership = ifc_reader.build_inventory(
        model, heuristics.INVENTORY_CATEGORIES, config.LIFT_LABEL_KEYWORDS, heuristics.LABEL_SUMMARY_TOP_N
    )
    inv["ifc_path"] = str(args.ifc)
    print_inventory(inv)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    exit_code = 0
    if args.mode == "site":
        inv["selection"] = {"mode": "site", "scope": "whole model; no storey selected"}
        run_site_pipeline(model, inv, args, t0)
    elif not args.list_storeys:
        storeys = ifc_reader.list_storeys(model)
        request = {"requested_name": args.storey, "requested_id": args.storey_id}
        try:
            selected = ifc_reader.select_storey(storeys, args.storey, args.storey_id)
        except ifc_reader.StoreySelectionError as e:
            print(f"\nERROR: {e}", file=sys.stderr)
            inv["selection"] = {**request, "error": str(e)}
            exit_code = 2
        else:
            inv["selection"] = {**request, "selected_global_id": selected.global_id}
            run_storey_pipeline(model, membership, selected, storeys, inv, args, t0)

    out_path = args.output_dir / "inventory.json"
    out_path.write_text(json.dumps(inv, indent=2, default=str))
    print(f"\nInventory written to {out_path}  ({time.time() - t0:.1f}s total)")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
