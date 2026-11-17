"""Combine per-model result frames (site plan + building storeys) for one overlay map.

Models share one local XY frame, so nothing is transformed or linked here: this module only keeps every source's
frames apart, makes derived ids unique across sources and unions the map bounds.
"""

from __future__ import annotations

import geopandas as gpd

# Ids generated per run (R000, R000.C0, B0.W000 ...) repeat in every model. IFC GlobalIds are unique and stay as they are.
DERIVED_ID_COLUMNS = ("region_id", "node_id", "centreline_id", "component_id")


def _tag(frame: gpd.GeoDataFrame, source: str) -> gpd.GeoDataFrame:
    if frame is None or not len(frame):
        return frame
    frame = frame.copy()
    for col in DERIVED_ID_COLUMNS:
        if col in frame.columns:
            frame[col] = f"{source}." + frame[col].astype(str)
    frame["source"] = source
    return frame


def combine_runs(runs: list[tuple[str, dict, list[float] | None]]) -> tuple[dict[str, dict], list[float] | None]:
    """runs: (source name, {frame key: GeoDataFrame}, bounds_xy_m or None).

    Returns ({source: frames with prefixed ids and a `source` column}, union of the bounds). Sources stay separate so the
    map can toggle each one; empty frames pass through unchanged and a source without bounds is ignored for the union.
    """
    names = [name for name, _, _ in runs]
    if len(set(names)) != len(names):
        raise ValueError(f"Duplicate source names: {names}")
    sources = {name: {key: _tag(frame, name) for key, frame in frames.items()} for name, frames, _ in runs}
    boxes = [b for _, _, b in runs if b]
    bounds = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)] if boxes else None
    return sources, bounds
