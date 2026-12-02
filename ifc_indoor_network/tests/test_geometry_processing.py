import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import shapely
from shapely.geometry import GeometryCollection, LineString, Point, Polygon

import config
import geometry_processing as gp
import heuristics
import ifc_reader


def _box_mesh(x0, y0, z0, x1, y1, z1):
    v = np.array([[x, y, z] for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)], dtype=float)
    faces = np.array([
        [0, 1, 3], [0, 3, 2], [4, 5, 7], [4, 7, 6],  # bottom, top
        [0, 1, 5], [0, 5, 4], [2, 3, 7], [2, 7, 6],  # vertical faces project to zero area
        [0, 2, 6], [0, 6, 4], [1, 3, 7], [1, 7, 5],
    ])
    return v, faces


def test_display_meshes_skip_railings_and_keep_other_parts(monkeypatch):
    from types import SimpleNamespace

    def part(gid, entity):
        return SimpleNamespace(GlobalId=gid, Name=gid, is_a=lambda: entity)

    railing, flight = part("rail", "IfcRailing"), part("flight", "IfcStairFlight")
    stair = SimpleNamespace(GlobalId="stair", IsDecomposedBy=[SimpleNamespace(RelatedObjects=[railing, flight])])
    model = SimpleNamespace(by_guid=lambda gid: stair)
    extracted = {"elements": {"stairs": [{"global_id": "stair", "entity": "IfcStair"}]}}
    meshed = []
    def iterate(model, elements, threads, subtract_openings=False):
        meshed.extend(e.GlobalId for e in elements)
        assert subtract_openings
        return {"flight": _box_mesh(0, 0, 0, 1, 1, 1)}
    monkeypatch.setattr(gp, "iterate_meshes", iterate)
    out = gp.collect_display_meshes(model, extracted, ["stairs"])
    assert meshed == ["stair", "flight"]
    assert out["stairs"][0]["global_id"] == "flight"


def test_mesh_footprint_box():
    v, f = _box_mesh(0, 0, 0, 4, 0.2, 3)
    fp = gp.mesh_footprint(v, f, 0.001)
    assert fp.is_valid and fp.area == pytest.approx(0.8)


def test_mesh_footprint_empty():
    assert gp.mesh_footprint(np.zeros((0, 3)), np.zeros((0, 3), dtype=int), 0.001).is_empty


def test_polygonal_part_drops_lines():
    geom = GeometryCollection([Polygon([(0, 0), (1, 0), (1, 1)]), LineString([(0, 0), (5, 5)]), Point(3, 3)])
    assert gp.polygonal_part(geom).area == pytest.approx(0.5)


def test_door_axis_runs_along_long_side():
    axis = gp.door_axis(shapely.box(10, 0, 10.9, 0.2))
    assert axis.length == pytest.approx(0.9)
    assert axis.centroid.y == pytest.approx(0.1)


def test_fill_outer_rings_fills_rooms():
    ring_wall = shapely.box(0, 0, 10, 10).difference(shapely.box(0.2, 0.2, 9.8, 9.8))
    assert gp.fill_outer_rings(ring_wall).area == pytest.approx(100)


def test_clean_polygons_drops_slivers():
    geom = shapely.union_all([shapely.box(0, 0, 5, 5), shapely.box(10, 10, 10.1, 10.1)])
    cleaned, log = gp.clean_polygons(geom, 0.5)
    assert cleaned.area == pytest.approx(25) and log["slivers_removed"] == 1


def _frames(walls, openings=(), doors=(), obstacles=(), covers=True):
    def frame(rows):
        rows = [{"global_id": gid, "entity": ent, "covers_walking_height": covers, "geometry": g} for gid, ent, g in rows]
        return gpd.GeoDataFrame(rows or {"geometry": []}, geometry="geometry", crs=None)
    return {
        "walls": frame(walls), "obstacles": frame(obstacles), "openings": frame(openings), "doors": frame(doors),
        "slabs": frame([]), "spaces": frame([]),
    }


@pytest.mark.parametrize("any_height, components", [(True, 2), (False, 1)])
def test_walls_not_spanning_walking_height_block_when_configured(monkeypatch, any_height, components):
    # A dividing wall entirely above/below the walking height (e.g. at a split level) separates the room only
    # under the conservative rule.
    monkeypatch.setattr(config, "WALLS_BLOCK_AT_ANY_HEIGHT", any_height)
    ring = shapely.box(0, 0, 10, 10).difference(shapely.box(0.2, 0.2, 9.8, 9.8))
    frames = _frames(walls=[("W1", "IfcWall", ring)])
    divider = _frames(walls=[("W2", "IfcWall", shapely.box(5, 0.2, 5.2, 9.8))], covers=False)["walls"]
    frames["walls"] = gpd.GeoDataFrame(pd.concat([frames["walls"], divider], ignore_index=True), geometry="geometry")
    extracted = {"elements": {"slabs": [], "openings": [], "doors": []}}
    s = gp.build_floor_plan(frames, extracted, config)["summary"]
    assert s["walkable"]["components"] == components
    assert s["excluded_not_spanning_walking_height"]["walls"] == (0 if any_height else 1)


def test_floor_plan_columns_close_wall_envelope():
    # Facade walls stop at two columns; without the columns the ring is open and nothing gets filled.
    ring = shapely.box(0, 0, 10, 10).difference(shapely.box(0.2, 0.2, 9.8, 9.8))
    walls = ring.difference(shapely.box(4, -1, 6, 1)).difference(shapely.box(4, 9, 6, 11))
    columns = [("C1", "IfcColumn", shapely.box(4, 0, 6, 0.5)), ("C2", "IfcColumn", shapely.box(4, 9.5, 6, 10))]
    extracted = {"elements": {"slabs": [], "openings": [], "doors": []}}
    open_plan = gp.build_floor_plan(_frames(walls=[("W1", "IfcWall", walls)]), extracted, config)["summary"]
    assert open_plan["footprint"]["area_m2"] < 10
    plan = gp.build_floor_plan(_frames(walls=[("W1", "IfcWall", walls)], obstacles=columns), extracted, config)["summary"]
    assert plan["footprint"]["area_m2"] == pytest.approx(100)
    assert plan["envelope_elements"] == {"walls": 1, "IfcColumn": 2}


def test_floor_plan_only_door_openings_open_walls():
    # Square room with one door opening and one window opening in the wall's west side.
    room = shapely.box(0, 0, 10, 10).difference(shapely.box(0.2, 0.2, 9.8, 9.8))
    corridor_wall = shapely.box(5, 0.2, 5.2, 9.8)  # splits the room in two
    door_op = shapely.box(4.9, 2, 5.3, 3)
    window_op = shapely.box(4.9, 6, 5.3, 7)
    frames = _frames(
        walls=[("W1", "IfcWall", room), ("W2", "IfcWall", corridor_wall)],
        openings=[("O1", "IfcOpeningElement", door_op), ("O2", "IfcOpeningElement", window_op)],
        doors=[("D1", "IfcDoor", door_op)],
    )
    extracted = {"elements": {
        "slabs": [],
        "openings": [{"global_id": "O1", "filling_kind": "door"}, {"global_id": "O2", "filling_kind": "window"}],
        "doors": [{"global_id": "D1", "name": "d", "opening": {"global_id": "O1"}, "host_element": {"global_id": "W2"},
                   "aggregated_in": None, "host_relationship_status": "opening_and_host"}],
    }}
    plan = gp.build_floor_plan(frames, extracted, config)
    s = plan["summary"]
    assert s["footprint_source"] == "derived_from_wall_envelope"
    assert s["walkable"]["components"] == 1
    walkable = plan["geometries"]["walkable"]
    assert walkable.area == pytest.approx(9.6 * 9.6 - 0.2 * 9.6 + 0.2 * 1.0)
    assert walkable.covers(shapely.Point(5.1, 2.5))
    assert not walkable.covers(shapely.Point(5.1, 6.5))
    assert set(plan["frames"]) == {"footprint", "door_cuts", "walkable"}
    assert set(plan["geometries"]) == {"footprint", "walkable"}
    assert "variant" not in plan["frames"]["walkable"]
    assert "naive" not in s["walkable"] and "opening_aware" not in s["walkable"]
    assert s["door_cuts"] == {"door_filled_opening": 1}
    assert s["doorways_still_blocked"] == []

    import network_generation

    net = network_generation.build_network(plan["frames"]["walkable"], plan["frames"]["door_cuts"], config)
    empty = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=None)
    conn = network_generation.build_connectors(net, empty, empty, [], config)
    assert conn["summary"]["doors_by_connection_status"] == {"connected": 1}
    assert "variant" not in net["summary"]


def test_floor_plan_unavailable_without_walls_or_slabs():
    frames = _frames(walls=[])
    plan = gp.build_floor_plan(frames, {"elements": {"slabs": [], "openings": [], "doors": []}}, config)
    assert plan["summary"]["footprint_source"] == "unavailable"
    assert plan["summary"]["footprint_unavailable_reason"]


def test_floor_plan_footprint_is_union_of_wall_envelope_and_floor_slabs():
    # Enclosed 10x10 room plus an open (wall-less) 10x10 deck slab next to it; a roof slab must be ignored.
    ring = shapely.box(0, 0, 10, 10).difference(shapely.box(0.2, 0.2, 9.8, 9.8))
    frames = _frames(walls=[("W1", "IfcWall", ring)])
    frames["slabs"] = gpd.GeoDataFrame([
        {"global_id": "S1", "geometry": shapely.box(10, 0, 20, 10)},
        {"global_id": "S2", "geometry": shapely.box(-50, -50, -40, -40)},
    ], geometry="geometry", crs=None)
    extracted = {"elements": {"slabs": [{"global_id": "S1", "is_floor_candidate": True},
                                        {"global_id": "S2", "is_floor_candidate": False}], "openings": [], "doors": []}}
    s = gp.build_floor_plan(frames, extracted, config)["summary"]
    assert s["footprint_source"] == "wall_envelope_and_floor_slabs"
    assert s["footprint"]["area_m2"] == pytest.approx(200) and s["footprint"]["components"] == 1
    assert s["footprint_parts_m2"]["slabs_only"] == pytest.approx(100)
    assert s["footprint_parts_m2"]["wall_envelope_only"] == pytest.approx(100)


def test_sample_level1_geometry(sample_ifc_path):
    model = ifc_reader.open_model(sample_ifc_path)
    membership = ifc_reader.build_membership(model)
    storeys = ifc_reader.list_storeys(model)
    extracted = ifc_reader.extract_storey_elements(model, membership, storeys[0], storeys, config)
    geom = gp.extract_geometry(model, extracted, storeys[0].world_z_m, config)
    s = geom["summary"]
    # Door axes include ~0.15 m frame/trim; a feet/metre mix-up would be far off.
    assert s["door_width_check"]["median_axis_minus_overall_width_m"] == pytest.approx(0.152, abs=0.01)
    minx, miny, maxx, maxy = s["bounds_xy_m"]
    assert 50 < maxx - minx < 150 and 50 < maxy - miny < 150
    walls = geom["frames"]["walls"]
    assert walls.geometry.is_valid.all() and (walls["area_m2"] > 0).all()

# --- Phase 13: site-plan geometry --------------------------------------------------------------

def _site_input(rows):
    return {"elements": [{"global_id": g, "entity": "IfcSlab", "name": g, "predefined_type": None, "parts": [], "included": True}
                         for g, *_ in rows]}


def _box(x0, y0, x1, y1, z0, z1):
    import numpy as np
    v = np.array([[x, y, z] for z in (z0, z1) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))], dtype=float)
    f = np.array([[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7]])  # top/bottom triangles suffice for an XY footprint
    return v, f


def test_site_geometry_unions_per_z_band_and_reports_overlap(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(config, "SITE_BUFFER_M", 0.0)
    boxes = {"a": _box(0, 0, 10, 4, 0, 0.3), "b": _box(8, 0, 20, 4, 0, 0.3), "bridge": _box(5, -2, 7, 6, 8, 8.3)}
    monkeypatch.setattr(gp, "iterate_meshes", lambda *a, **k: boxes)
    model = SimpleNamespace(by_guid=lambda g: SimpleNamespace(Representation=object()))
    out = gp.extract_site_geometry(model, _site_input([(g,) for g in boxes]), config)
    s = out["summary"]
    assert [b["area_m2"] for b in s["bands"]] == [80.0, 16.0]  # a+b merged (overlap counted once); bridge separate
    assert len(s["band_overlaps"]) == 1 and s["band_overlaps"][0]["bands"] == ["B0", "B1"]
    assert s["band_overlaps"][0]["area_m2"] == 8.0  # bridge crosses the path in plan
    assert len(out["frames"]["walkable"]) == 2


@pytest.mark.parametrize("buffer_m, expected_components", [(0.0, 3), (0.2, 2)])
def test_site_buffer_expands_and_bridges_nearby_footprints_per_band(monkeypatch, buffer_m, expected_components):
    from types import SimpleNamespace
    boxes = {"a": _box(0, 0, 4, 4, 0, 0.3), "b": _box(4.3, 0, 8.3, 4, 0, 0.3),
             "bridge": _box(0, 0, 4, 4, 8, 8.3)}
    monkeypatch.setattr(gp, "iterate_meshes", lambda *a, **k: boxes)
    monkeypatch.setattr(config, "SITE_BUFFER_M", buffer_m)
    monkeypatch.setattr(heuristics, "SITE_SIMPLIFY_M", 0.0)
    model = SimpleNamespace(by_guid=lambda g: SimpleNamespace(Representation=object()))
    out = gp.extract_site_geometry(model, _site_input([(g,) for g in boxes]), config)
    walkable = out["frames"]["walkable"]
    assert len(walkable) == expected_components
    assert set(walkable["band"]) == {"B0", "B1"}
    assert out["summary"]["buffer_m"] == buffer_m
    if buffer_m:
        assert walkable[walkable["band"] == "B0"].geometry.iloc[0].covers(shapely.Point(4.15, 2))
        assert out["summary"]["clean_log"]["B0"]["buffer_area_added_m2"] > 0
        assert out["summary"]["bounds_xy_m"][0] == pytest.approx(-0.2)
    else:
        assert out["summary"]["clean_log"]["B0"]["buffer_area_added_m2"] == 0


@pytest.mark.parametrize("buffer_m", [-0.1, float("nan"), float("inf")])
def test_site_buffer_rejects_invalid_values(monkeypatch, buffer_m):
    monkeypatch.setattr(config, "SITE_BUFFER_M", buffer_m)
    with pytest.raises(ValueError, match="SITE_BUFFER_M"):
        gp.extract_site_geometry(None, {"elements": []}, config)


def test_site_geometry_reports_elements_without_geometry(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(gp, "iterate_meshes", lambda *a, **k: {})
    model = SimpleNamespace(by_guid=lambda g: SimpleNamespace(Representation=None))
    out = gp.extract_site_geometry(model, _site_input([("x",)]), config)
    assert out["summary"]["geometry_status"] == {"no_representation": 1}
    assert out["summary"]["no_geometry"] == ["x"] and out["summary"]["bounds_xy_m"] is None


def test_rough_polygon_fills_small_holes_keeps_large_and_simplifies():
    outer = [(0, 0), (60, 0), (60, 0.05), (60, 40), (0, 40)]  # 0.05 m kink on the boundary
    small, large = [(5, 5), (7, 5), (7, 7), (5, 7)], [(20, 10), (50, 10), (50, 30), (20, 30)]  # 4 m2 and 600 m2
    rough = gp.rough_polygon(Polygon(outer, [small, large]), min_hole_area=100.0, simplify_m=0.25)
    assert len(rough.interiors) == 1 and abs(Polygon(rough.interiors[0]).area - 600) < 1e-6
    assert len(rough.exterior.coords) == 5  # kink removed
