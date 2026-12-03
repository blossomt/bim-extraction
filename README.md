# IFC to Indoor Walking Network

This prototype derives an approximate walking network from IFC building and
site models. It is intended for visual inspection and experimentation, not as
a validated routing, accessibility, or means-of-escape tool.

## Extraction flow

```mermaid
flowchart TD
    A["Read the IFC model and pick one storey"] --> B["Identify the floor boundary from enclosing walls, columns and slabs"]
    A --> C["Identify doors in walls"]
    B --> D["Identify rooms and remaining corridor-like regions"]
    C --> D
    D --> E["Create room centre nodes and corridor centrelines"]
    E --> F["Connect doors and lifts to the network"]
    F --> G["Output 2D/3D map"]
```

## Business rules

### Building mode

| Rule | Action |
|---|---|
| Select storey | Select one `IfcBuildingStorey` by exact `Name`, then case-insensitive `Name`, or by `GlobalId`. |
| Resolve membership | Include elements linked to the selected storey through explicit spatial containment or supported explicit relationships. Do not assign membership by geometry; use placement height only as a diagnostic. |
| Read IFC elements | Read storey `IfcWall` (including subtypes), `IfcSlab`, `IfcSpace`, `IfcDoor`, `IfcOpeningElement`, `IfcStair`, `IfcStairFlight`, configured obstacles, and lift candidates. |
| Classify walls | Use `Pset_WallCommon.IsExternal` to classify walls as external or internal. Keep classification unknown when the property is absent. |
| Build floor footprint | Combine the wall, curtain-wall, and column envelope with slabs whose `PredefinedType` is `FLOOR`, `BASESLAB`, or `NOTDEFINED`. Close small gaps and fill outer rings. |
| Derive walkable area | Subtract wall and obstacle footprints from the footprint, then remove slivers and very narrow components. Keep `IfcSpace` geometry for comparison/display, not as the authoritative walkable area. |
| Apply walking-height rule | Use 1.0 m above storey elevation as the default test height. Require obstacles to span this height to affect walking. By default, let walls and related openings apply at any height; when `WALLS_BLOCK_AT_ANY_HEIGHT` is false, require them to span the test height. |
| Apply door-passage rule | Cut a wall only at its own explicitly related, door-filled opening when usable geometry exists under the wall-height rule. Also allow an aggregated `IfcDoor` to cut its own `IfcCurtainWall` footprint. Do not make window-filled, unfilled, unrelated, or inferred openings passable. |
| Classify regions | Split walkable space at door cuts. Classify a region as a room when rectangularity is at least 0.85 and bounding aspect ratio is at most 3.0; otherwise classify it as a corridor. |
| Generate network access | Give rooms one interior point. Generate corridor centrelines only at clear widths of at least 1.0 m. Connect door and eligible lift access points to adjacent regions; flag corridor snaps that exceed their limit. |
| Identify lift access | Treat `IfcTransportElement` as explicit IFC identification and keyword matches as label-only candidates. Make an access-point candidate only when the name matches `^Elevator_LandingDoor`; do not infer entrances from geometry or proximity. |
| Use contextual elements | Extract stairs and stair flights for context, without cross-storey connections. Use `IfcSpace` labels for display only, not membership or network topology. |

### Site mode

| Rule | Action |
|---|---|
| Select site elements | Use only classes in `SITE_ELEMENT_RULES`: all `IfcRamp` elements and `IfcCivilElement` elements labelled `FOOTPATH`. Ignore unlisted classes, including `IfcSlab`. |
| Apply site labels | For classes with a label list, include an element only when its `PredefinedType` or `ObjectType` matches a label, case-insensitively. |
| Exclude site elements | Apply configured property-set and name-pattern exclusions. By default, exclude ramps when `SGPset_Ramp.Vehicular` is `true`. |
| Separate stacked paths | Group included footprints into elevation bands before union and centreline generation. |
| Expand site footprints | Buffer footprints by 0.2 m by default before union; this can bridge gaps up to approximately twice the buffer distance. Set the buffer to zero to disable expansion. |

### Model-specific filters

Edit [`ifc_indoor_network/config.py`](ifc_indoor_network/config.py) to adapt
storey selection, obstacle classes, lift naming, walking height, and site
element/property/name filters. Edit
[`ifc_indoor_network/combine_config.py`](ifc_indoor_network/combine_config.py)
to choose the site model and building/storey inputs for combined mode.

## Setup and run

Use Python 3.11. From the repository root, create and activate a virtual
environment and install dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r .\ifc_indoor_network\requirements.txt
```

Run commands from `ifc_indoor_network`:

```powershell
cd ifc_indoor_network
python main.py --ifc "data/20210219Architecture.ifc" --storey "Level 1"
python main.py --ifc "data/20210219Architecture.ifc" --list-storeys
python main.py --mode site --ifc "path/to/site.ifc"
python main.py --mode combine
```

Building and site modes require `--ifc`; combined mode uses the configured
inputs. Use `--storey-id <GlobalId>` when storey names are ambiguous,
`--output-dir <directory>` to choose an output folder, and `--no-3d` to skip
the optional building-mode 3D view. Run `python main.py --help` for all options.
Tests: `python -m pytest -q`.

## Outputs

By default, outputs are written to
[`ifc_indoor_network/output/`](ifc_indoor_network/output/). Building mode
produces an interactive 2D map, an optional 3D map, `inventory.json`, and
`summary.json`. Site and combined modes produce 2D maps and JSON summaries.
Maps can be opened directly in a browser. The screenshots in
[`docs/images/`](docs/images/) show the sample building model.

Geometry is an approximation, not a guarantee of legal, accessible, or
connected travel. IFC relationships and properties are the evidence for
semantics; do not infer missing relationships or classifications. Coordinates
use the IFC local frame unless an explicitly configured display transformation
is used.

## Credits

The sample IFC model (`20210219Architecture.ifc`) is from the
[Open IFC Model Repository](https://openifcmodel.cs.auckland.ac.nz/),
University of Auckland. The model file is not included in this repository.
