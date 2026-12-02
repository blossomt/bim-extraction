"""Site and building inputs for the combined map."""

from pathlib import Path

# Models must share a local XY frame; each building selects one storey.
_DATA = Path(__file__).resolve().parent / "data"
COMBINE_SITE_IFC = _DATA / "D24026_AR_SITE_BMC73.ifc.bin.ifc"
COMBINE_BUILDINGS = [
    {"name": "144A", "ifc": _DATA / "D24026_AR_BLK144A_LOWZONE_BMC73.ifc.bin.ifc", "storey": "144A-1st STOREY"},
    {"name": "144B", "ifc": _DATA / "D24026_AR_BLK144B_LOWZONE_BMC73.ifc.bin.ifc", "storey": "144B-1st STOREY"},
    {"name": "145A", "ifc": _DATA / "D24026_AR_BLK145A_LOWZONE_BMC73.ifc.bin.ifc", "storey": "145A-1st STOREY"},
]
