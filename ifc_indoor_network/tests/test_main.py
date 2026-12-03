import pytest
import json

import combine_config
import main


@pytest.mark.parametrize("args", [[], ["--storey", "Level 1"], ["--list-storeys"]])
def test_ifc_argument_is_required(args, capsys):
    with pytest.raises(SystemExit) as exc:
        main.parse_args(args)
    assert exc.value.code == 2
    assert "the following arguments are required: --ifc" in capsys.readouterr().err


@pytest.mark.parametrize("flags", [["--storey", "Level 1"], ["--storey-id", "X"], ["--list-storeys"]])
def test_site_mode_rejects_storey_flags(flags, capsys):
    with pytest.raises(SystemExit) as exc:
        main.parse_args(["--ifc", "a.ifc", "--mode", "site", *flags])
    assert exc.value.code == 2
    assert "cannot be used with --mode site" in capsys.readouterr().err


def test_combine_mode_reads_site_from_separate_manifest(monkeypatch, tmp_path, capsys):
    site = tmp_path / "chosen-site.ifc"
    monkeypatch.setattr(combine_config, "COMBINE_SITE_IFC", site)
    monkeypatch.setattr(combine_config, "COMBINE_BUILDINGS", [])
    opened = []
    def open_model(path):
        opened.append(path)
        raise FileNotFoundError(str(path))
    monkeypatch.setattr(main.ifc_reader, "open_model", open_model)
    assert main.main(["--mode", "combine", "--no-3d", "--output-dir", str(tmp_path)]) == 2
    assert opened == [site]
    assert "chosen-site.ifc" in capsys.readouterr().err


@pytest.mark.parametrize("flags", [["--ifc", "a.ifc"], ["--storey", "Level 1"], ["--storey-id", "X"], ["--list-storeys"]])
def test_combine_mode_rejects_single_model_flags(flags, capsys):
    with pytest.raises(SystemExit) as exc:
        main.parse_args(["--mode", "combine", *flags])
    assert exc.value.code == 2
    assert "cannot be used with --mode combine" in capsys.readouterr().err


def test_site_mode_still_requires_ifc(capsys):
    with pytest.raises(SystemExit):
        main.parse_args(["--mode", "site"])
    assert "the following arguments are required: --ifc" in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["building", "site"])
def test_sla_basemap_is_combined_only(mode, capsys):
    with pytest.raises(SystemExit) as exc:
        main.parse_args(["--mode", mode, "--ifc", "test.ifc", "--sla-basemap"])
    assert exc.value.code == 2
    assert "--sla-basemap requires --mode combine" in capsys.readouterr().err


@pytest.mark.parametrize("mode,sla", [("site", False), ("combine", False), ("combine", True)])
def test_site_and_combine_only_write_2d_without_no_3d_flag(mode, sla, tmp_path, monkeypatch):
    site_result = {
        "extracted": {"summary": {}},
        "geom": {"frames": {}, "summary": {"bounds_xy_m": None}},
        "network": {"regions": [], "centrelines": [], "summary": {}},
    }
    monkeypatch.setattr(main, "compute_site_network", lambda model: site_result)
    monkeypatch.setattr(main.ifc_reader, "open_model", lambda path: object())
    monkeypatch.setattr(combine_config, "COMBINE_BUILDINGS", [])

    def write_map(*args, **kwargs):
        assert kwargs.get("sla_basemap", False) == sla
        path = args[5]
        path.write_text("<html>map</html>", encoding="utf-8")
        return path

    monkeypatch.setattr(main.visualisation, "build_floor_map", write_map)
    args = main.parse_args(
        ["--mode", mode, "--output-dir", str(tmp_path)]
        + (["--ifc", "site.ifc"] if mode == "site" else [])
        + (["--sla-basemap"] if sla else [])
    )
    if mode == "site":
        main.run_site_pipeline(object(), {}, args, 0)
    else:
        assert main.run_combine_pipeline(args, 0) == 0
    expected = "site_plan.html" if mode == "site" else "combined_plan.html"
    assert {p.name for p in tmp_path.iterdir()} == {expected, "summary.json"}
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert ("display_georeferencing" in summary) == sla
    if sla:
        assert summary["display_georeferencing"]["source_crs"] == "EPSG:3414"
