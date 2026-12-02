import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.spatial
import ifcopenshell.api.type
import ifcopenshell.guid
import pytest

import config
import ifc_reader
from ifc_reader import StoreyInfo, StoreySelectionError, select_storey


def _storey(name, gid, elev=0.0):
    return StoreyInfo(gid, name, None, elev, elev, elev, "B")


STOREYS = [_storey("Level 1", "A"), _storey("Level 7", "B", 30), _storey("Level 7A", "C", 27)]


def test_storey_world_z_uses_placement_not_relative_elevation():
    # Elevation is relative to a building placed at 5.5 m; meshes use world Z 26.0 m.
    assert StoreyInfo("G", "Offset storey", None, 20500.0, 20.5, 26.0, "B").world_z_m == 26.0
    assert StoreyInfo("G", "No placement", None, 3000.0, 3.0, None, "B").world_z_m == 3.0


class TestSelectStorey:
    def test_exact(self):
        assert select_storey(STOREYS, "Level 7").global_id == "B"

    def test_case_insensitive_without_partial_match(self):
        assert select_storey(STOREYS, "level 7").global_id == "B"

    def test_no_match_lists_available(self):
        with pytest.raises(StoreySelectionError, match="Level 7A"):
            select_storey(STOREYS, "Level 9")

    def test_case_insensitive_ambiguity(self):
        storeys = [_storey("Ground", "G1"), _storey("GROUND", "G2")]
        with pytest.raises(StoreySelectionError, match="ambiguous"):
            select_storey(storeys, "ground")

    def test_duplicate_exact_names_require_id(self):
        storeys = [_storey("L1", "X"), _storey("L1", "Y")]
        with pytest.raises(StoreySelectionError, match="--storey-id"):
            select_storey(storeys, "L1")
        assert select_storey(storeys, "L1", global_id="Y").global_id == "Y"

    def test_unknown_id(self):
        with pytest.raises(StoreySelectionError):
            select_storey(STOREYS, None, global_id="nope")


@pytest.fixture
def model():
    f = ifcopenshell.file(schema="IFC4")
    new = lambda cls, name=None: ifcopenshell.api.root.create_entity(f, ifc_class=cls, name=name)
    project = new("IfcProject", "P")
    site, building = new("IfcSite"), new("IfcBuilding", "B")
    storey = new("IfcBuildingStorey", "Level 1")
    space = new("IfcSpace", "101")
    ifcopenshell.api.aggregate.assign_object(f, products=[site], relating_object=project)
    ifcopenshell.api.aggregate.assign_object(f, products=[building], relating_object=site)
    ifcopenshell.api.aggregate.assign_object(f, products=[storey], relating_object=building)
    ifcopenshell.api.aggregate.assign_object(f, products=[space], relating_object=storey)

    wall = new("IfcWall", "wall")
    proxy_in_space = new("IfcBuildingElementProxy", "in space")
    in_building = new("IfcBuildingElementProxy", "in building")
    ifcopenshell.api.spatial.assign_container(f, products=[wall], relating_structure=storey)
    ifcopenshell.api.spatial.assign_container(f, products=[proxy_in_space], relating_structure=space)
    ifcopenshell.api.spatial.assign_container(f, products=[in_building], relating_structure=building)
    new("IfcColumn", "orphan")

    opening, door = new("IfcOpeningElement", "op"), new("IfcDoor", "door")
    f.create_entity("IfcRelVoidsElement", GlobalId=ifcopenshell.guid.new(), RelatingBuildingElement=wall, RelatedOpeningElement=opening)
    f.create_entity("IfcRelFillsElement", GlobalId=ifcopenshell.guid.new(), RelatingOpeningElement=opening, RelatedBuildingElement=door)

    win_opening, window = new("IfcOpeningElement", "win_op"), new("IfcWindow", "window")
    f.create_entity("IfcRelVoidsElement", GlobalId=ifcopenshell.guid.new(), RelatingBuildingElement=wall, RelatedOpeningElement=win_opening)
    f.create_entity("IfcRelFillsElement", GlobalId=ifcopenshell.guid.new(), RelatingOpeningElement=win_opening, RelatedBuildingElement=window)

    loose_door = new("IfcDoor", "loose door")
    landing = new("IfcBuildingElementProxy", "Elevator_LandingDoor2L_2-4:LandingDoor2L:1")
    car = new("IfcBuildingElementProxy", "Elevator_CarDoor2L_2-4:CarDoor2L:2")
    ifcopenshell.api.spatial.assign_container(f, products=[window, loose_door, landing, car], relating_structure=storey)
    return f


def _by_name(membership, name):
    return next(m for m in membership.values() if m.name == name)


class TestMembership:
    def test_direct_containment(self, model):
        m = _by_name(ifc_reader.build_membership(model), "wall")
        assert m.storey_name == "Level 1" and m.is_direct

    def test_via_space(self, model):
        m = _by_name(ifc_reader.build_membership(model), "in space")
        assert m.storey_name == "Level 1" and not m.is_direct
        assert m.path[0].startswith("contained_in:IfcSpace")

    def test_door_via_opening_and_host_wall(self, model):
        m = _by_name(ifc_reader.build_membership(model), "door")
        assert m.storey_name == "Level 1"
        assert [p.split(":")[0] for p in m.path] == ["fills", "voids", "contained_in"]

    def test_unassigned_is_not_guessed(self, model):
        membership = ifc_reader.build_membership(model)
        orphan = _by_name(membership, "orphan")
        assert orphan.storey_global_id is None and orphan.path == []
        above = _by_name(membership, "in building")
        assert above.storey_global_id is None and above.stopped_at.startswith("IfcBuilding")

    def test_space_is_aggregated(self, model):
        m = _by_name(ifc_reader.build_membership(model), "101")
        assert m.storey_name == "Level 1"

    def test_storey_counts(self, model):
        membership = ifc_reader.build_membership(model)
        counts = ifc_reader.storey_category_counts(model, membership, ["IfcWall", "IfcDoor", "IfcColumn"])
        storey_gid = model.by_type("IfcBuildingStorey")[0].GlobalId
        assert counts[storey_gid]["IfcWall"] == {"direct": 1}
        assert counts[storey_gid]["IfcDoor"] == {"direct": 1, "indirect": 1}
        assert counts[None]["IfcColumn"] == {"unassigned": 1}


class TestExtraction:
    @pytest.fixture
    def extracted(self, model):
        membership = ifc_reader.build_membership(model)
        storeys = ifc_reader.list_storeys(model)
        return ifc_reader.extract_storey_elements(model, membership, storeys[0], storeys, config)

    def _one(self, extracted, cat, name):
        return next(r for r in extracted["elements"][cat] if r["name"] == name)

    def test_only_storey_members(self, extracted):
        names = {r["name"] for recs in extracted["elements"].values() for r in recs}
        assert "orphan" not in names and "in building" not in names

    def test_wall_without_pset_is_unknown(self, extracted):
        wall = self._one(extracted, "walls", "wall")
        assert wall["classification"] == "unknown" and wall["classification_source"] is None
        assert len(wall["openings"]) == 2

    def test_door_relationships(self, extracted):
        door = self._one(extracted, "doors", "door")
        assert door["host_relationship_status"] == "opening_and_host"
        assert door["host_element"]["name"] == "wall" and door["opening"]["name"] == "op"
        loose = self._one(extracted, "doors", "loose door")
        assert loose["host_relationship_status"] == "no_fills_relationship" and loose["host_element"] is None

    def test_openings_distinguish_doors_and_windows(self, extracted):
        assert extracted["summary"]["openings_by_filling"] == {"door": 1, "window": 1}

    def test_lift_labels_are_flagged(self, extracted):
        landing = self._one(extracted, "lifts", "Elevator_LandingDoor2L_2-4:LandingDoor2L:1")
        car = self._one(extracted, "lifts", "Elevator_CarDoor2L_2-4:CarDoor2L:2")
        assert landing["identification"] == "label_only" and landing["is_access_point_candidate"]
        assert car["role"] == "car_door" and not car["is_access_point_candidate"]


def test_count_entities_reports_schema_gaps():
    f = ifcopenshell.file(schema="IFC2X3")
    counts = ifc_reader.count_entities(f, ["IfcWall", "IfcMapConversion"])
    assert counts == {"IfcWall": 0, "IfcMapConversion": None}


# --- Phase 13: site-plan mode ---------------------------------------------------------------

def _site_model(schema="IFC4"):
    f = ifcopenshell.file(schema=schema)
    def new(cls, name=None, object_type=None, **kw):
        e = ifcopenshell.api.root.create_entity(f, ifc_class=cls, name=name, **kw)
        e.ObjectType = object_type
        return e
    new("IfcSlab", "slab")  # IfcSlab is not selected by the default rules
    new("IfcRamp", "ramp")
    new("IfcRamp", "ramp 2", predefined_type="STRAIGHT_RUN_RAMP")
    new("IfcWall", "not walkable")
    if schema != "IFC2X3":
        new("IfcCivilElement", "walk", object_type="FOOTPATH")
        new("IfcCivilElement", "Footpath edge", object_type="footpath")  # case-insensitive
        new("IfcCivilElement", "drain", object_type="INTERNALDRAIN")
        new("IfcCivilElement", "unlabelled")
    return f


def test_site_default_rules_select_footpath_and_any_ramp_not_slabs():
    out = ifc_reader.extract_site_elements(_site_model(), config)
    by_name = {r["name"]: r for r in out["elements"]}
    assert "slab" not in by_name and "not walkable" not in by_name  # unlisted classes are never read
    assert {n for n, r in by_name.items() if r["included"]} == {"ramp", "ramp 2", "walk", "Footpath edge"}
    assert "INTERNALDRAIN" in by_name["drain"]["exclusion_reason"]
    assert "UNSET" in by_name["unlabelled"]["exclusion_reason"]
    assert out["summary"]["counts_by_entity"] == {"IfcRamp": {"included": 2, "excluded": 0},
                                                  "IfcCivilElement": {"included": 2, "excluded": 2}}
    assert all("storey_global_id" not in r for r in out["elements"])  # no storey assignment in site mode


def test_site_rules_are_configurable(monkeypatch):
    monkeypatch.setitem(config.SITE_ELEMENT_RULES, "IfcSlab", None)
    monkeypatch.setitem(config.SITE_ELEMENT_RULES, "IfcCivilElement", ["FOOTPATH", "DRIVEWAY"])
    monkeypatch.setitem(config.SITE_ELEMENT_RULES, "IfcRamp", ["STRAIGHT_RUN_RAMP"])
    monkeypatch.setattr(config, "SITE_EXCLUDE_NAME_PATTERNS", ["edge"])
    out = ifc_reader.extract_site_elements(_site_model(), config)
    assert {r["name"] for r in out["elements"] if r["included"]} == {"slab", "ramp 2", "walk"}
    assert [r["exclusion_reason"] for r in out["elements"] if r["name"] == "Footpath edge"] == ["name matches 'edge'"]


def test_site_ramps_exclude_only_boolean_vehicular_true_and_report_issues():
    f = _site_model()
    ramps = f.by_type("IfcRamp")
    ramps[0].Name = "vehicular"
    ramps[1].Name = "pedestrian"
    invalid = ifcopenshell.api.root.create_entity(f, ifc_class="IfcRamp", name="invalid")
    missing = ifcopenshell.api.root.create_entity(f, ifc_class="IfcRamp", name="missing")
    for element, value in [(ramps[0], True), (ramps[1], False), (invalid, "TRUE")]:
        pset = ifcopenshell.api.pset.add_pset(f, product=element, name="SGPset_Ramp")
        ifcopenshell.api.pset.edit_pset(f, pset=pset, properties={"Vehicular": value})
    out = ifc_reader.extract_site_elements(f, config)
    by_name = {r["name"]: r for r in out["elements"]}
    assert not by_name["vehicular"]["included"]
    assert by_name["vehicular"]["exclusion_reason"] == "SGPset_Ramp.Vehicular is true"
    assert all(by_name[name]["included"] for name in ("pedestrian", "invalid", "missing"))
    assert out["summary"]["ramp_vehicular_property"] == {"true": 1, "false": 1, "invalid": 1, "missing": 1}
    assert {r["global_id"] for r in out["summary"]["ramp_vehicular_issues"]} == {invalid.GlobalId, missing.GlobalId}
    assert out["summary"]["vehicular_ramps_excluded"][0]["global_id"] == ramps[0].GlobalId


def test_site_ramp_inherits_vehicular_property_from_type():
    f = _site_model()
    ramp = f.by_type("IfcRamp")[0]
    ramp_type = ifcopenshell.api.root.create_entity(f, ifc_class="IfcRampType", name="vehicular type")
    pset = ifcopenshell.api.pset.add_pset(f, product=ramp_type, name="SGPset_Ramp")
    ifcopenshell.api.pset.edit_pset(f, pset=pset, properties={"Vehicular": True})
    ifcopenshell.api.type.assign_type(f, related_objects=[ramp], relating_type=ramp_type)
    record = next(r for r in ifc_reader.extract_site_elements(f, config)["elements"] if r["global_id"] == ramp.GlobalId)
    assert record["vehicular"] is True
    assert record["exclusion_reason"] == "SGPset_Ramp.Vehicular is true"
    occurrence_pset = ifcopenshell.api.pset.add_pset(f, product=ramp, name="SGPset_Ramp")
    ifcopenshell.api.pset.edit_pset(f, pset=occurrence_pset, properties={"Vehicular": False})
    record = next(r for r in ifc_reader.extract_site_elements(f, config)["elements"] if r["global_id"] == ramp.GlobalId)
    assert record["vehicular"] is False
    assert record["included"]


def test_site_property_exclusions_are_configurable(monkeypatch):
    f = _site_model()
    ramp = f.by_type("IfcRamp")[0]
    pset = ifcopenshell.api.pset.add_pset(f, product=ramp, name="SGPset_Ramp")
    ifcopenshell.api.pset.edit_pset(f, pset=pset, properties={"Vehicular": True})
    monkeypatch.setattr(config, "SITE_EXCLUDE_PSET_VALUES", {})
    out = ifc_reader.extract_site_elements(f, config)
    record = next(r for r in out["elements"] if r["global_id"] == ramp.GlobalId)
    assert record["included"] and record["vehicular"] is True
    assert out["summary"]["property_exclusion_rules"] == {}
    assert not out["summary"]["vehicular_ramps_excluded"]
    monkeypatch.setattr(config, "SITE_EXCLUDE_PSET_VALUES", {"IfcRamp": {"SGPset_Ramp": {"Vehicular": False}}})
    out = ifc_reader.extract_site_elements(f, config)
    assert next(r for r in out["elements"] if r["global_id"] == ramp.GlobalId)["included"]
    ifcopenshell.api.pset.edit_pset(f, pset=pset, properties={"Vehicular": False})
    out = ifc_reader.extract_site_elements(f, config)
    assert next(r for r in out["elements"] if r["global_id"] == ramp.GlobalId)["exclusion_reason"] == "SGPset_Ramp.Vehicular is false"


def test_site_property_exclusions_reject_non_boolean_values(monkeypatch):
    monkeypatch.setattr(config, "SITE_EXCLUDE_PSET_VALUES", {"IfcRamp": {"SGPset_Ramp": {"Vehicular": "true"}}})
    with pytest.raises(ValueError, match="SITE_EXCLUDE_PSET_VALUES"):
        ifc_reader.extract_site_elements(_site_model(), config)


def test_civil_element_missing_in_ifc2x3_is_reported():
    f = ifcopenshell.file(schema="IFC2X3")  # api.root needs an owner history in IFC2X3, so create entities directly
    f.create_entity("IfcRamp", GlobalId=ifcopenshell.guid.new(), Name="ramp")
    out = ifc_reader.extract_site_elements(f, config)
    assert out["summary"]["types_not_in_schema"] == ["IfcCivilElement"]
    assert out["summary"]["included"] == 1


def test_civil_element_in_ifc4x3_is_selected_by_label():
    f = ifcopenshell.file(schema="IFC4X3_ADD2")
    ifcopenshell.api.root.create_entity(f, ifc_class="IfcCivilElement", name="kerb").ObjectType = "FOOTPATH"
    out = ifc_reader.extract_site_elements(f, config)
    assert out["summary"]["types_not_in_schema"] == []
    assert out["summary"]["counts_by_entity"]["IfcCivilElement"]["included"] == 1
