from html.parser import HTMLParser
import json
import re

import geopandas as gpd
import numpy as np
import pytest
import shapely

import config
import network_generation as ng
import visualisation


class _Resources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"script", "img"} and "src" in attrs:
            self.urls.append(attrs["src"])
        if tag == "link" and "href" in attrs:
            self.urls.append(attrs["href"])


def test_build_floor_map_is_standalone(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    walls = gpd.GeoDataFrame([{
        "name": "Test wall", "global_id": "W1", "category": "walls",
        "entity": "IfcWall", "storey": "Test", "status": "ok", "info": "",
        "properties": "FireRating=60", "geometry": shapely.box(0, 0, 1, 0.2),
    }], geometry="geometry", crs=None)
    nodes = gpd.GeoDataFrame([{
        "region_id": "R1", "doors": 1, "geometry": shapely.Point(1, 1),
    }], geometry="geometry", crs=None)
    out = visualisation.build_floor_map(
        {"walls": walls, "net_room_nodes": nodes}, "model.ifc", "Level 9", 12.4,
        [0, 0, 4, 4], tmp_path / "nested" / "floor_plan.html",
    )
    text = out.read_text(encoding="utf-8")
    resources = _Resources()
    resources.feed(text)
    assert not resources.urls
    assert all(url.strip("'\"").startswith(("data:", "#")) for url in re.findall(r"url\(([^)]+)\)", text))
    assert "data:image/png;base64," in text
    assert "W1" in text and "FireRating=60" not in text
    assert "L.control.layers(" in text and "new L.CircleMarker(" in text
    assert "model.ifc" in text and "Level 9" in text and "Run time: 12 seconds" in text and "geographic" not in text
    assert "<details><summary><b style='font-size:13px'>Indoor walking network (prototype)</b></summary>" in text
    assert "Processing summary" not in text
    assert "Walls (1)" in text and "Room nodes (1)" in text
    assert "naive" not in text and "opening_aware" not in text


def test_map_draws_footprint_and_drops_secondary_layers(tmp_path):
    def frame(**cols):
        return gpd.GeoDataFrame([{**cols, "geometry": shapely.box(0, 0, 4, 4)}], geometry="geometry", crs=None)
    frames = {"footprint": frame(area_m2=16.0, source="derived_from_wall_envelope"),
              "walls": frame(name="w", global_id="W", category="walls", entity="IfcWall", info="classification=internal"),
              "doors": frame(name="d", global_id="D", category="doors", entity="IfcDoor", info=""),
              # frames the map no longer draws: they must not produce layers
              "lifts": frame(name="l", global_id="L", category="lifts", entity="IfcTransportElement", info=""),
              "obstacles": gpd.GeoDataFrame([
                  {"name": "column", "global_id": "O", "category": "obstacles", "entity": "IfcColumn",
                   "info": "", "geometry": shapely.box(0, 0, 4, 4)},
                  {"name": "curtain wall", "global_id": "CW", "category": "obstacles", "entity": "IfcCurtainWall",
                   "info": "", "geometry": shapely.box(0, 0, 4, 4)},
              ], geometry="geometry", crs=None),
              "door_cuts": frame(door_name="x", door_global_id="D", cut_kind="door_filled_opening"),
              "walkable": frame(component_id="W000", area_m2=1.0)}
    text = visualisation.build_floor_map(frames, "m.ifc", "L1", 1.0, [0, 0, 4, 4], tmp_path / "m.html").read_text(encoding="utf-8")
    assert "Building footprint (walls + floor slabs) (1)" in text and "Walls (1)" in text
    assert "Columns (1)" in text and f'"fillColor": "{visualisation.WALL}"' in text
    assert "Doors (1)" in text and '"global_id": "D"' in text
    assert f'"fillColor": "{visualisation.DOOR}"' in text
    for gone in ("Lift", "IfcCurtainWall", '"global_id": "CW"', "Door cuts", "Walkable area", "Connector issue",
                 "Internal wall", "External wall"):
        assert gone not in text, gone


def test_svy21_display_transform_keeps_analysis_geometry_unchanged():
    frame = gpd.GeoDataFrame([{"global_id": "P1", "geometry": shapely.Point(26200, 29800)}],
                             geometry="geometry")
    transformed = visualisation._display_frame(frame, True)
    assert transformed.geometry.iloc[0].x == pytest.approx(103.8171448593)
    assert transformed.geometry.iloc[0].y == pytest.approx(1.2857750713)
    assert transformed["global_id"].tolist() == ["P1"]
    assert frame.crs is None and frame.geometry.iloc[0].x == 26200
    with pytest.raises(ValueError, match="SVY21"):
        visualisation._display_frame(frame.set_crs(epsg=4326), True)


def test_combined_sla_map_transforms_polygons_lines_points_and_bounds(tmp_path):
    frames = {
        "walls": gpd.GeoDataFrame([{"category": "walls", "entity": "IfcWall", "global_id": "W1",
                                   "geometry": shapely.box(26200, 29800, 26210, 29810)}], geometry="geometry"),
        "net_centrelines": gpd.GeoDataFrame([{
            "geometry": shapely.LineString([(26200, 29800), (26210, 29810)]),
        }], geometry="geometry"),
        "net_room_nodes": gpd.GeoDataFrame([{
            "doors": 1, "geometry": shapely.Point(26200, 29800),
        }], geometry="geometry"),
    }
    path = visualisation.build_floor_map(
        {"144A": frames}, "test.ifc", "site + building", 1, [26200, 29800, 26210, 29810],
        tmp_path / "sla.html", sources=True, sla_basemap=True,
    )
    text = path.read_text(encoding="utf-8")
    assert "L.CRS.EPSG3857" in text and "L.CRS.Simple" not in text
    assert "https://www.onemap.gov.sg/maps/tiles/Grey/{z}/{x}/{y}.png" in text
    assert "GreyLite" not in text
    assert "Singapore Land Authority" in text and "om_logo.png" in text
    assert "tileerror" in text and "SLA tiles could not load" in text
    assert "not declared in these IFC files" in text
    assert '"coordinates": [26200' not in text
    assert text.count("103.817144859") >= 3  # polygon, line and point
    fits = re.findall(r"\.fitBounds\(\s*(\[\[.*?\]\])", text)
    assert fits
    bounds = json.loads(fits[-1])
    assert bounds[0] == pytest.approx([1.2857750713, 103.8171448593], abs=1e-6)
    assert bounds[1][0] > bounds[0][0] and bounds[1][1] > bounds[0][1]
    assert "144A" in text and "W1" in text


@pytest.mark.parametrize("sources", [False, True])
def test_map_hides_regions_blocked_doorways_and_derived_popup_fields(tmp_path, sources):
    doorways = gpd.GeoDataFrame([
        {"name": "blocked", "door_global_id": "D1", "connection_status": "blocked_doorway",
         "geometry": shapely.Point(1, 1)},
        {"name": "open", "door_global_id": "D2", "connection_status": "connected",
         "geometry": shapely.Point(2, 1)},
        {"name": "unconnected", "door_global_id": "D3", "connection_status": "unconnected",
         "geometry": shapely.Point(3, 1)},
    ], geometry="geometry", crs=None)
    rooms = gpd.GeoDataFrame([
        {"region_id": "R1", "ifc_space": "OFFICE", "doors": 1, "geometry": shapely.Point(2, 2)},
    ], geometry="geometry", crs=None)
    lines = gpd.GeoDataFrame([{"centreline_id": "C99", "region_id": "R1", "length_m": 5,
                               "geometry": shapely.LineString([(0, 0), (3, 0)])}], geometry="geometry")
    connectors = gpd.GeoDataFrame([{"source_name": "secret-source", "distance_m": 2, "kind": "room_spoke",
                                   "geometry": shapely.LineString([(0, 1), (3, 1)])}], geometry="geometry")
    regions = gpd.GeoDataFrame([{"region_id": "R1", "area_m2": 5, "geometry": shapely.box(0, 0, 4, 4)}],
                               geometry="geometry")
    footprint = gpd.GeoDataFrame([{"area_m2": 16, "geometry": shapely.box(0, 0, 4, 4)}], geometry="geometry")
    frames = {"net_door_access": doorways, "net_room_nodes": rooms, "net_centrelines": lines,
              "net_connectors": connectors, "net_regions": regions, "footprint": footprint}
    text = visualisation.build_floor_map(
        {"test": frames} if sources else frames, "m.ifc", "L1", 1.0, [0, 0, 4, 4], tmp_path / "m.html", sources=sources,
    ).read_text(encoding="utf-8")
    assert "Blocked / unconnected doorway" not in text and "Walkable region" not in text
    assert '"door_global_id": "D1"' not in text and '"door_global_id": "D2"' in text and '"door_global_id": "D3"' not in text
    assert "OFFICE" in text and "Unconnected doorways" not in text
    assert "Room nodes (1)" in text and "Doorway nodes (1)" in text
    assert re.search(rf'"fillColor": "{visualisation.ROOM_NODE}"[^}}]*"radius": 3[^}}]*}};\s*return new L\.CircleMarker\(latlng, opts\)', text)
    for field in ('"area_m2"', '"distance_m"', '"length_m"', '"source_name"', '"centreline_id"', '"region_id"'):
        assert field not in text


def test_build_3d_view(tmp_path):
    walkable = shapely.union_all([shapely.box(0, 0, 4, 4), shapely.box(4, 1.5, 4.2, 2.5), shapely.box(4.2, 0, 6.2, 12)])
    cuts = gpd.GeoDataFrame([{"door_global_id": "D1", "geometry": shapely.box(4, 1.5, 4.2, 2.5)}], geometry="geometry", crs=None)
    comps = gpd.GeoDataFrame([{"component_id": "O000", "geometry": walkable}], geometry="geometry", crs=None)
    net = ng.build_network(comps, cuts, config)
    empty = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=None)
    conn = ng.build_connectors(net, empty, empty, [], config)
    verts = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 3]], dtype=float)
    faces = np.array([[0, 1, 2], [0, 1, 3]])
    meshes = {"walls": [{"global_id": "W1", "name": "wall", "entity": "IfcWall", "parent_global_id": None,
                         "verts": verts, "faces": faces}]}
    out, _fig = visualisation.build_3d_view(meshes, net, conn, "Test", 0.0, tmp_path / "v.html")
    text = out.read_text(encoding="utf-8")
    assert "walls (1)" in text and "corridor centreline" in text and "geographic" not in text
    assert not re.search(r"<script[^>]*\bsrc=", text) and "Plotly.newPlot" in text  # plotly.js embedded: offline


def test_3d_default_categories_and_hidden_spaces(tmp_path):
    mesh = {"global_id": "S1", "name": "space", "entity": "IfcSpace", "parent_global_id": None,
            "verts": np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype=float),
            "faces": np.array([[0, 1, 2]])}
    empty = gpd.GeoDataFrame({"geometry": []}, geometry="geometry")
    net = ng.build_network(empty, empty, config)
    conn = ng.build_connectors(net, empty, empty, [], config)
    _, fig = visualisation.build_3d_view({"spaces": [mesh]}, net, conn, "Test", 0.0, tmp_path / "v.html")
    assert fig.data[0].visible == "legendonly"


def test_3d_network_hides_regions_and_unconnected_doorways():
    empty_lines = gpd.GeoDataFrame({"geometry": []}, geometry="geometry")
    regions = gpd.GeoDataFrame([{"kind": "room", "region_id": "R1", "area_m2": 1, "doors": 1,
                                 "geometry": shapely.box(0, 0, 1, 1)}], geometry="geometry")
    rooms = gpd.GeoDataFrame([{"node_id": "N1", "ifc_space": "OFFICE", "doors": 1,
                               "geometry": shapely.Point(0.5, 0.5)}], geometry="geometry")
    doors = gpd.GeoDataFrame([
        {"name": "blocked", "door_global_id": "D1", "connection_status": "blocked_doorway", "geometry": shapely.Point(1, 1)},
        {"name": "open", "door_global_id": "D2", "connection_status": "connected", "geometry": shapely.Point(2, 1)},
        {"name": "unconnected", "door_global_id": "D3", "connection_status": "unconnected", "geometry": shapely.Point(3, 1)},
    ], geometry="geometry")
    traces = visualisation._network_traces(
        {"regions": regions, "centrelines": empty_lines, "room_nodes": rooms},
        {"connectors": empty_lines, "door_access": doors, "lift_access": empty_lines}, 0.0,
    )
    assert len(traces) == 2
    room, doorway = traces
    assert room.name == "room nodes (1)" and room.marker.size == 3 and "N1" not in room.hovertext[0]
    assert doorway.name == "doorway nodes (1)" and "D2" in doorway.hovertext[0]


@pytest.mark.parametrize("z_clip", [None, 10.6])
def test_build_3d_view_without_storey_geometry(tmp_path, z_clip):
    empty = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=None)
    net = ng.build_network(empty, empty, config)
    conn = ng.build_connectors(net, empty, empty, [], config)
    out, fig = visualisation.build_3d_view(
        {}, net, conn, "Storey -1", 7.6, tmp_path / "empty.html", z_clip_m=z_clip,
    )
    assert out.is_file()
    assert len(fig.data) == 0
    assert "No displayable geometry" in out.read_text(encoding="utf-8")
    assert fig.layout.scene.aspectratio.x is None
    assert fig.layout.scene.xaxis.visible is False


@pytest.mark.parametrize("horizontal_extent", [0, 4])
def test_build_3d_view_with_meshes_but_no_walkable_regions(tmp_path, horizontal_extent):
    empty = gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=None)
    net = ng.build_network(empty, empty, config)
    conn = ng.build_connectors(net, empty, empty, [], config)
    meshes = {"walls": [{
        "global_id": "W1", "name": "wall", "entity": "IfcWall", "parent_global_id": None,
        "verts": np.array([
            [10, 20, 0], [10 + horizontal_extent, 20, 0], [10, 20 + horizontal_extent / 2, 3],
        ], dtype=float),
        "faces": np.array([[0, 1, 2]]),
    }]}
    out, fig = visualisation.build_3d_view(meshes, net, conn, "Test", 0.0, tmp_path / "meshes.html")
    assert out.is_file() and len(fig.data) == 1
    if horizontal_extent == 0:
        assert fig.layout.scene.aspectmode == "data"
        assert fig.layout.scene.aspectratio.x is None
        return
    assert tuple(fig.layout.scene.xaxis.range) == (10, 14)
    assert tuple(fig.layout.scene.yaxis.range) == (20, 22)
    assert fig.layout.scene.aspectratio.x == 1
    assert fig.layout.scene.aspectratio.y == 0.5
    assert fig.layout.scene.aspectratio.z == 0.875
