from pathlib import Path

import pytest

import main


@pytest.mark.parametrize("args", [[], ["--storey", "Level 1"], ["--list-storeys"]])
def test_ifc_argument_is_required(args, capsys):
    with pytest.raises(SystemExit) as exc:
        main.parse_args(args)
    assert exc.value.code == 2
    assert "the following arguments are required: --ifc" in capsys.readouterr().err


def test_explicit_ifc_path_is_preserved():
    args = main.parse_args(["--ifc", "chosen.ifc", "--storey", "Level 1"])
    assert args.ifc == Path("chosen.ifc")
    assert args.storey == "Level 1"


def test_mode_defaults_to_building():
    args = main.parse_args(["--ifc", "a.ifc"])
    assert args.mode == "building"
    assert args.storey  # config default applied


def test_site_mode_without_storey_flags():
    args = main.parse_args(["--ifc", "a.ifc", "--mode", "site"])
    assert args.mode == "site"


@pytest.mark.parametrize("flags", [["--storey", "Level 1"], ["--storey-id", "X"], ["--list-storeys"]])
def test_site_mode_rejects_storey_flags(flags, capsys):
    with pytest.raises(SystemExit) as exc:
        main.parse_args(["--ifc", "a.ifc", "--mode", "site", *flags])
    assert exc.value.code == 2
    assert "cannot be used with --mode site" in capsys.readouterr().err


def test_combine_mode_needs_no_ifc():
    assert main.parse_args(["--mode", "combine"]).mode == "combine"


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
