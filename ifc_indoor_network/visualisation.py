"""Folium 2D local maps, opt-in SVY21/SLA combined maps, and optional Plotly 3D views."""

from __future__ import annotations

import base64
import html
from pathlib import Path

import folium
import numpy as np
import plotly.graph_objects as go
from pyproj import Transformer
import shapely

VENDOR_DIR = Path(__file__).resolve().parent / "vendor"

BUILDING_3D_CATEGORIES = ["walls", "obstacles", "doors", "stairs", "lifts", "spaces"]


def _offline_map_header() -> str:
    parts = []
    for library in ("leaflet", "jquery", "bootstrap"):
        license_text = (VENDOR_DIR / f"LICENSE-{library}").read_text(encoding="utf-8")
        parts.append(f"<!--\n{license_text}\n-->")
    for filename in ("leaflet.css", "bootstrap.min.css"):
        css = (VENDOR_DIR / filename).read_text(encoding="utf-8")
        if filename == "leaflet.css":
            for image in ("layers.png", "layers-2x.png", "marker-icon.png"):
                data = base64.b64encode((VENDOR_DIR / "images" / image).read_bytes()).decode("ascii")
                css = css.replace(f"images/{image}", f"data:image/png;base64,{data}")
        css = "\n".join(line for line in css.splitlines() if "sourceMappingURL=" not in line)
        parts.append(f"<style>{css}</style>")
    for filename in ("leaflet.js", "jquery.min.js"):
        js = (VENDOR_DIR / filename).read_text(encoding="utf-8")
        js = "\n".join(line for line in js.splitlines() if "sourceMappingURL=" not in line)
        parts.append(f"<script>{js}</script>")
    return "\n".join(parts)

def _style(fill, line=None, weight=1, opacity=0.5, dash=None):
    return lambda _f: {"fillColor": fill, "color": line or fill, "weight": weight, "fillOpacity": opacity, "dashArray": dash}


# One colour per thing the viewer compares: building footprint, walls, site surfaces and the network.
FOOTPRINT, WALL, DOOR, SITE = "#d9d9d9", "#4d4d4d", "#bdbdbd", "#bcbd22"
CENTRELINE, CONNECTOR, ROOM_NODE, DOORWAY = "#0055ff", "#2ca02c", "#e6550d", "#2ca02c"

# (layer name, frame key, style function, shown by default). Drawn in this order, so later layers sit on top.
LAYERS = [
    ("IFC · Building footprint (walls + floor slabs)", "footprint", _style(FOOTPRINT, "#999999", opacity=0.7), True),
    ("IFC · Site footpaths and ramps", "site_elements", _style(SITE, "#8c8d1a", opacity=0.45), True),
    ("IFC · Walls", "walls", _style(WALL, opacity=0.8), True),
    ("IFC · Columns", "columns", _style(WALL, opacity=0.8), True),
    ("IFC · Doors", "doors", _style(DOOR, "#999999", opacity=0.85), True),
    ("Network · Centreline (pygeoops)", "net_centrelines", lambda _f: {"color": CENTRELINE, "weight": 2.5, "opacity": 0.9}, True),
    ("Network · Connectors (door \u2192 network)", "net_connectors", lambda _f: {"color": CONNECTOR, "weight": 2, "opacity": 0.9}, True),
]


# (layer name, frame key, colour, radius, row filter, shown by default)
POINT_LAYERS = [
    ("Network · Room nodes", "net_room_nodes", ROOM_NODE, 3, lambda g: g[g["doors"] > 0], True),
    ("Network · Doorway nodes", "net_door_access", DOORWAY, 3,
     lambda g: g[g["connection_status"].str.startswith("connected")], True),
]

ELEMENT_POPUP_FIELDS = ["name", "global_id", "entity", "info"]
# Derived layers only show relevant IFC labels and identifiers.
DERIVED_POPUP_FIELDS = {
    "net_room_nodes": ["ifc_space"],
    "net_door_access": ["name", "door_global_id"],
}

LEGEND = [  # (swatch kind, colour, label)
    ("box", FOOTPRINT, "Building footprint (walls + floor slabs)"),
    ("box", WALL, "Wall / column"),
    ("box", DOOR, "Door"),
    ("box", SITE, "Site footpath / ramp"),
    ("line", CENTRELINE, "Centreline (pygeoops)"),
    ("line", CONNECTOR, "Connector (door \u2192 network)"),
    ("dot", ROOM_NODE, "Room node"),
    ("dot", DOORWAY, "Doorway node"),
]


def _legend_html() -> str:
    rows = []
    for kind, colour, label in LEGEND:
        if kind == "box":
            sw = f"<span style='display:inline-block;width:14px;height:10px;background:{colour};border:1px solid #777'></span>"
        elif kind == "dot":
            sw = f"<span style='display:inline-block;width:9px;height:9px;border-radius:50%;background:{colour};margin:0 2px'></span>"
        else:
            style = "dashed" if kind == "dash" else "solid"
            sw = f"<span style='display:inline-block;width:14px;border-top:3px {style} {colour};vertical-align:middle'></span>"
        rows.append(f"<div style='margin:1px 0'>{sw}&nbsp;{html.escape(label)}</div>")
    return "".join(rows)


def _panel(css: str, body: str) -> folium.Element:
    return folium.Element(
        f"<div style='position:fixed;z-index:9999;background:rgba(255,255,255,0.92);padding:6px 10px;"
        f"border:1px solid #bbb;border-radius:4px;font:11px/1.35 sans-serif;box-shadow:0 1px 3px rgba(0,0,0,.15);{css}'>"
        f"{body}</div>"
    )


def _keep(gdf, fields):
    """Popup fields only; everything else stays out of the GeoJSON (no style function reads feature properties)."""
    return list(dict.fromkeys(fields + ["geometry"]))


def _popup_fields(gdf, key):
    wanted = DERIVED_POPUP_FIELDS.get(key, []) if "category" not in gdf.columns else ELEMENT_POPUP_FIELDS
    return [f for f in wanted if f in gdf.columns]


def _display_frame(gdf, sla_basemap: bool):
    if not sla_basemap:
        return gdf
    if gdf.crs is None:
        gdf = gdf.set_crs(epsg=3414)
    elif gdf.crs.to_epsg() != 3414:
        raise ValueError("SLA basemap requires IFC world XY in SVY21 / EPSG:3414")
    return gdf.to_crs(epsg=4326)


def _add_layers(m: folium.Map, frames: dict, prefix: str = "", sla_basemap: bool = False) -> None:
    """Polygon/line layers then point layers for one set of frames; `prefix` tells sources apart in the layer control."""
    for label, key, style, show in LAYERS:
        gdf = frames.get("obstacles") if key == "columns" else frames.get(key)
        if key == "columns" and gdf is not None and len(gdf):
            gdf = gdf[gdf["entity"] == "IfcColumn"]
        gdf = gdf[~gdf.geometry.is_empty] if gdf is not None and len(gdf) else None
        if gdf is None or len(gdf) == 0:
            continue
        gdf = _display_frame(gdf, sla_basemap)
        is_element = "category" in gdf.columns
        fields = _popup_fields(gdf, key)
        folium.GeoJson(
            gdf[_keep(gdf, fields)].to_json(), name=f"{prefix}{label} ({len(gdf)})", show=show, style_function=style,
            tooltip=folium.GeoJsonTooltip(fields=fields[:1] if is_element else fields[:2], labels=not is_element) if fields else None,
            popup=folium.GeoJsonPopup(fields=fields, max_width=420) if fields else None,
        ).add_to(m)

    for label, key, colour, radius, select, show in POINT_LAYERS:
        gdf = frames.get(key)
        gdf = select(gdf) if gdf is not None and len(gdf) else None
        if gdf is None or len(gdf) == 0:
            continue
        gdf = _display_frame(gdf, sla_basemap)
        fields = _popup_fields(gdf, key)
        folium.GeoJson(
            gdf[_keep(gdf, fields)].to_json(), name=f"{prefix}{label} ({len(gdf)})", show=show,
            marker=folium.CircleMarker(radius=radius, color="white", weight=1, fill=True, fill_color=colour, fill_opacity=1),
            tooltip=folium.GeoJsonTooltip(fields=fields[:2]) if fields else None,
            popup=folium.GeoJsonPopup(fields=fields, max_width=420) if fields else None,
        ).add_to(m)


def build_floor_map(frames: dict | dict[str, dict], ifc_name: str, storey_name: str, run_seconds: float,
                    bounds_xy: list[float] | None, out_path: Path, title: str = "Indoor walking network (prototype)",
                    scope_label: str = "Storey", sources: bool = False, note: str | None = None,
                    sla_basemap: bool = False) -> Path:
    """`frames` is one set of frames, or {source: frames} when `sources` is True (one layer group per source)."""
    m = folium.Map(location=[1.3, 103.8] if sla_basemap else [0, 0],
                   zoom_start=11 if sla_basemap else 2, crs="EPSG3857" if sla_basemap else "Simple",
                   tiles=None, control_scale=sla_basemap, prefer_canvas=True)
    # This map uses GeoJSON/CircleMarker, not Bootstrap JS or AwesomeMarkers.
    m.default_js, m.default_css = [], []
    m.get_root().header.add_child(folium.Element(_offline_map_header()), name="offline_assets")
    m.get_root().header.add_child(folium.Element(
        "<style>.leaflet-container{background:#f4f4f2}"
        ".leaflet-control-layers{font-size:11px}.leaflet-control-layers label{margin-bottom:1px}</style>"))

    if sla_basemap:
        tiles = folium.TileLayer(
            "https://www.onemap.gov.sg/maps/tiles/Grey/{z}/{x}/{y}.png",
            name="SLA OneMap Grey", min_zoom=11, max_zoom=22, max_native_zoom=19,
            attr='<img src="https://www.onemap.gov.sg/web-assets/images/logo/om_logo.png" '
                 'style="height:20px;width:20px;"/>&nbsp;'
                 '<a href="https://www.onemap.gov.sg/" target="_blank" rel="noopener noreferrer">'
                 'OneMap</a>&nbsp;&copy;&nbsp;contributors&nbsp;&#124;&nbsp;'
                 '<a href="https://www.sla.gov.sg/" target="_blank" rel="noopener noreferrer">'
                 'Singapore Land Authority</a>',
        ).add_to(m)
        m.get_root().html.add_child(_panel(
            "top:10px;right:10px;display:none", "<span role='alert'>SLA tiles could not load. "
            "Check internet access or the OneMap service.</span>",
        ), name="sla_tile_error")
        m.get_root().script.add_child(folium.Element(
            "document.addEventListener('DOMContentLoaded', function() {"
            f"{tiles.get_name()}.on('tileerror', function() {{"
            "document.querySelector('[role=\"alert\"]').parentElement.style.display = 'block';"
            "});});"
        ))
        note = (f"{note} " if note else "") + (
            "Display: SVY21 / EPSG:3414 world XY transformed to WGS84, "
            "per user-confirmed CORENET X convention (not declared in these IFC files). "
            "SLA basemap requires internet access."
        )

    for name, source_frames in (frames.items() if sources else [("", frames)]):
        _add_layers(m, source_frames, f"{name} · " if name else "", sla_basemap)

    folium.LayerControl(collapsed=True).add_to(m)
    if bounds_xy:
        if sla_basemap:
            bounds_xy = list(Transformer.from_crs(3414, 4326, always_xy=True).transform_bounds(
                *bounds_xy, errcheck=True,
            ))
        minx, miny, maxx, maxy = bounds_xy
        m.fit_bounds([[miny, minx], [maxy, maxx]])

    root = m.get_root().html
    root.add_child(_panel(
        "top:10px;left:60px;max-width:46vw",
        f"<details><summary><b style='font-size:13px'>{html.escape(title)}</b></summary>"
        f"<div style='margin-top:4px'>"
        f"Source file: <code>{html.escape(ifc_name)}</code><br>"
        f"{html.escape(scope_label)}: <code>{html.escape(storey_name)}</code><br>"
        f"Run time: {run_seconds:.0f} seconds<br>"
        + (f"<i>{html.escape(note)}</i><br>" if note else "")
        + "</div></details>"
    ))
    root.add_child(_panel("bottom:20px;right:10px;max-height:55vh;overflow:auto",
                          f"<details open><summary><b>Legend</b></summary>{_legend_html()}</details>"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    m.save(str(out_path))
    return out_path


# --- Optional Plotly 3D view -----------------------------------------------------------------

MESH_STYLE = {  # group -> (colour, opacity); translucent walls keep the floor-level network visible
    "walls": ("#9a9a9a", 0.3),
    "IfcColumn": ("#8c564b", 0.8),
    "IfcCurtainWall": ("#9ecae1", 0.25),
    "doors": (DOOR, 1.0),
    "stairs": ("#9467bd", 1.0),
    "lifts": ("#ff7f0e", 1.0),
    "spaces": ("#ffe08a", 0.25),
}


def _mesh_trace(group: str, items: list[dict], visible) -> go.Mesh3d:
    verts, faces, text, offset = [], [], [], 0
    for it in items:
        v, f = it["verts"], it["faces"]
        verts.append(v)
        faces.append(f + offset)
        label = f"{it['entity']}: {(it['name'] or '')[:40]}<br>{it['global_id']}"
        text.extend([label] * len(v))
        offset += len(v)
    v, f = np.vstack(verts).astype(np.float32), np.vstack(faces).astype(np.int32)
    colour, opacity = MESH_STYLE.get(group, ("#7f7f7f", 1.0))
    return go.Mesh3d(x=v[:, 0], y=v[:, 1], z=v[:, 2], i=f[:, 0], j=f[:, 1], k=f[:, 2], color=colour, opacity=opacity,
                     flatshading=True, name=f"{group} ({len(items)})", hovertext=text, hoverinfo="text",
                     showlegend=True, visible=visible)


def _line_trace(geoms, z: float, colour: str, name: str, width: int = 4) -> go.Scatter3d | None:
    xs, ys = [], []
    for g in geoms:
        for part in shapely.get_parts(g):
            c = np.asarray(part.coords)
            xs.extend(list(c[:, 0]) + [None]); ys.extend(list(c[:, 1]) + [None])
    if not xs:
        return None
    return go.Scatter3d(x=xs, y=ys, z=[z if x is not None else None for x in xs], mode="lines", name=name,
                        line={"color": colour, "width": width}, hoverinfo="skip")


def _point_trace(gdf, z: float, colour: str, name: str, label_cols: list[str], size: int = 4) -> go.Scatter3d | None:
    if gdf is None or len(gdf) == 0:
        return None
    label_cols = [c for c in label_cols if c in gdf.columns]
    text = ["<br>".join(f"{c}: {row[c]}" for c in label_cols) for _, row in gdf.iterrows()]
    return go.Scatter3d(x=gdf.geometry.x, y=gdf.geometry.y, z=[z] * len(gdf), mode="markers", name=f"{name} ({len(gdf)})",
                        marker={"size": size, "color": colour}, hovertext=text, hoverinfo="text" if label_cols else "skip")


def _network_traces(network: dict, connectors: dict, elevation_m: float) -> list:
    z_net = elevation_m + 0.1
    traces = []
    traces.append(_line_trace(network["centrelines"].geometry, z_net, "#0055ff", "corridor centreline"))
    conn = connectors["connectors"]
    if len(conn):
        traces.append(_line_trace(conn[conn["kind"] == "room_spoke"].geometry, z_net, "#e6550d", "room spokes", 3))
        traces.append(_line_trace(conn[conn["kind"] == "corridor_snap"].geometry, z_net, "#2ca02c", "corridor snaps", 3))
    rooms = network["room_nodes"]
    traces.append(_point_trace(rooms[rooms["doors"] > 0] if len(rooms) else rooms, z_net, "#e6550d", "room nodes",
                               ["ifc_space"], 3))
    doors = connectors["door_access"]
    traces.append(_point_trace(doors[doors["connection_status"].str.startswith("connected")] if len(doors) else doors,
                               z_net, "#2ca02c", "doorway nodes", ["name", "door_global_id"], 3))
    traces.append(_point_trace(connectors["lift_access"], z_net, "#9467bd", "lift access (label-only)",
                               ["name", "lift_global_id"], 6))
    traces = [t for t in traces if t is not None]
    for t in traces:
        t.update(legendgroup="network", legendgrouptitle_text="Walking network")
    return traces


def _scene_layout(meshes: dict, regions, elevation_m: float, z_clip_m: float | None) -> tuple[dict, str]:
    """3D scene (axes, true-scale aspect from the visible ranges) and the explanatory note."""
    note = "IFC world coordinates in metres. Legend toggles layers; drag to rotate."
    all_verts = [it["verts"] for items in meshes.values() for it in items]
    xy_sources = [v[:, :2] for v in all_verts if len(v)]
    if len(regions) and not regions.geometry.is_empty.all():
        xy_sources.append(np.asarray(regions.total_bounds).reshape(2, 2))
    z0 = elevation_m - 0.5
    z1 = z_clip_m if z_clip_m is not None else max((float(v[:, 2].max()) for v in all_verts), default=elevation_m + 3)
    if z_clip_m is not None:
        note += f" View clipped at Z = {z_clip_m:.1f} m (next storey); some elements extend higher."
    axis_style = {"backgroundcolor": "#fafafa", "gridcolor": "#e5e5e5", "showspikes": False}
    scene = {
        "aspectmode": "data",
        "xaxis": {"title": "X (m)", **axis_style},
        "yaxis": {"title": "Y (m)", **axis_style},
        "zaxis": {"title": "Z (m)", "nticks": 3, **axis_style},
        "camera": {"eye": {"x": 0.45, "y": -1.1, "z": 0.75}},
    }
    if xy_sources:
        xy = np.vstack(xy_sources)
        if not np.isfinite(xy).all() or not np.isfinite([z0, z1]).all():
            raise ValueError("Cannot build 3D view: geometry bounds or storey elevations are not finite.")
        (x0, y0), (x1, y1) = xy.min(axis=0), xy.max(axis=0)
        span = max(x1 - x0, y1 - y0)
        if span > 0:
            # Use visible ranges, not the full, unclipped mesh Z extent.
            scene.update(
                aspectmode="manual",
                aspectratio={"x": (x1 - x0) / span, "y": (y1 - y0) / span, "z": (z1 - z0) / span},
            )
            scene["xaxis"]["range"] = [x0, x1]
            scene["yaxis"]["range"] = [y0, y1]
        scene["zaxis"]["range"] = [z0, z1]
    else:
        note += " No displayable geometry or walkable regions for the selected storey."
        for axis in ("xaxis", "yaxis", "zaxis"):
            scene[axis]["visible"] = False
    return scene, note


def build_3d_view(meshes: dict, network: dict, connectors: dict, storey_name: str, elevation_m: float,
                  out_path: Path, z_clip_m: float | None = None) -> tuple[Path, go.Figure]:
    traces = [_mesh_trace(group, items, "legendonly" if group == "spaces" else True)
              for group, items in meshes.items() if items]
    for t in traces:
        t.update(legendgroup="ifc", legendgrouptitle_text="IFC elements")
    traces += _network_traces(network, connectors, elevation_m)
    scene, note = _scene_layout(meshes, network["regions"], elevation_m, z_clip_m)

    fig = go.Figure(traces)
    fig.update_layout(
        title=f"{storey_name} — IFC elements and derived walking network (3D)",
        annotations=[{"text": note, "xref": "paper", "yref": "paper", "x": 0, "y": 1.0, "showarrow": False,
                      "font": {"size": 11, "color": "#555"}}],
        scene=scene,
        legend={"itemsizing": "constant", "groupclick": "toggleitem", "bgcolor": "rgba(255,255,255,0.8)"},
        margin={"l": 0, "r": 0, "t": 50, "b": 0},
        paper_bgcolor="white",
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.write_html(str(out_path), include_plotlyjs=True)  # embed plotly.js so the file works offline
    return out_path, fig
