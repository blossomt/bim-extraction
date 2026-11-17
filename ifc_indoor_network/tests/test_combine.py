import pytest
from shapely.geometry import LineString, box

import combine
import geometry_processing as gp


def _frames():
    return {
        "net_regions": gp.gdf([{"region_id": "R000", "kind": "corridor", "geometry": box(0, 0, 4, 2)}]),
        "net_centrelines": gp.gdf([{"centreline_id": "R000.C0", "region_id": "R000", "geometry": LineString([(0, 1), (4, 1)])}]),
        "walls": gp.gdf([{"global_id": "ABC", "geometry": box(0, 0, 1, 1)}]),
    }


def test_ids_are_prefixed_per_source_and_global_ids_kept():
    out, _ = combine.combine_runs([("site", _frames(), [0, 0, 4, 2]), ("144A", _frames(), [10, 10, 14, 12])])
    assert out["site"]["net_regions"]["region_id"].tolist() == ["site.R000"]
    assert out["144A"]["net_centrelines"]["centreline_id"].tolist() == ["144A.R000.C0"]
    assert out["144A"]["net_centrelines"]["region_id"].tolist() == ["144A.R000"]  # still matches its region
    assert out["144A"]["walls"]["global_id"].tolist() == ["ABC"]  # IFC GlobalIds are not rewritten
    assert set(out["144A"]["walls"]["source"]) == {"144A"}


def test_bounds_are_unioned_and_missing_bounds_ignored():
    _, bounds = combine.combine_runs([("a", {}, [0, 1, 4, 5]), ("b", {}, [-2, 3, 10, 4]), ("c", {}, None)])
    assert bounds == [-2, 1, 10, 5]
    assert combine.combine_runs([("a", {}, None)])[1] is None


def test_empty_and_missing_frames_pass_through_and_input_is_not_mutated():
    frames = {"walls": gp.gdf([]), "doors": None, "net_regions": _frames()["net_regions"]}
    out, _ = combine.combine_runs([("site", frames, None)])
    assert len(out["site"]["walls"]) == 0 and out["site"]["doors"] is None
    assert frames["net_regions"]["region_id"].tolist() == ["R000"] and "source" not in frames["net_regions"]


def test_duplicate_source_names_are_rejected():
    with pytest.raises(ValueError, match="Duplicate"):
        combine.combine_runs([("a", {}, None), ("a", {}, None)])
