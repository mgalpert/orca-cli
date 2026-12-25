"""Tests for pure-offline .3mf inspection against synthetic single- and dual-extruder projects."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest

from orca_cli.inspect3mf import H2C_LEFT_ONLY_X_MM, inspect_3mf

SCRATCH_RISER_DIR = Path(os.environ.get("ORCA_CLI_RISER_FIXTURES", "__nonexistent_fixtures__"))


def _write_synthetic_3mf(
    dest: Path,
    *,
    project_settings: dict,
    filament_maps: str = "2",
    min_x: float = 50.0,
    max_x: float = 120.0,
    scale_x: float = 1.0,
    include_slice_info: bool = True,
    has_filament_switcher: bool = True,
    active_slots: list[tuple[int, str, float]] | None = None,
    include_gcode: bool = True,
) -> Path:
    slots = active_slots or [(1, "#000000", 42.5)]
    model_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
  <resources>
    <object id="2" type="model">
      <mesh>
        <vertices>
          <vertex x="{min_x}" y="20" z="0"/>
          <vertex x="{max_x}" y="20" z="0"/>
          <vertex x="{min_x}" y="80" z="30"/>
          <vertex x="{max_x}" y="80" z="30"/>
        </vertices>
        <triangles>
          <triangle v1="0" v2="1" v3="2"/>
        </triangles>
      </mesh>
    </object>
  </resources>
  <build>
    <item objectid="2" transform="{scale_x} 0 0 0 1 0 0 0 1 0 0 0" printable="1"/>
  </build>
</model>"""

    model_settings_xml = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="2">
    <metadata key="name" value="TestPart.stl"/>
    <metadata key="extruder" value="1"/>
  </object>
  <plate>
    <metadata key="plater_id" value="1"/>
    <metadata key="plater_name" value="Plate 1"/>
    <model_instance>
      <metadata key="object_id" value="2"/>
      <metadata key="instance_id" value="0"/>
    </model_instance>
  </plate>
</config>"""

    fil_xml = "\n".join(
        f'    <filament id="{sid}" type="PLA" color="{col}" used_m="14.2" used_g="{wt}"/>'
        for sid, col, wt in slots
    )
    slice_info_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<config>
  <plate>
    <metadata key="index" value="1"/>
    <metadata key="prediction" value="3720"/>
    <metadata key="weight" value="{sum(s[2] for s in slots):.2f}"/>
    <metadata key="filament_maps" value="{filament_maps}"/>
    <metadata key="has_filament_switcher" value="{'true' if has_filament_switcher else 'false'}"/>
    <metadata key="outside" value="false"/>
    <metadata key="support_used" value="false"/>
{fil_xml}
  </plate>
</config>"""

    gcode = """; HEADER_BLOCK_START
; OrcaSlicer 2.3.1
; model printing time: 58m 10s; total estimated time: 1h 2m 0s
; total layer number: 150
; total filament weight [g] : 42.50
; max_z_height: 30.00
; HEADER_BLOCK_END
G28
"""
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", model_xml)
        zf.writestr("Metadata/project_settings.config", json.dumps(project_settings))
        zf.writestr("Metadata/model_settings.config", model_settings_xml)
        if include_slice_info:
            zf.writestr("Metadata/slice_info.config", slice_info_xml)
        if include_gcode:
            zf.writestr("Metadata/plate_1.gcode", gcode)
    return dest


def test_synthetic_clean_h2c_3mf_passes(tmp_path: Path):
    f = _write_synthetic_3mf(
        tmp_path / "clean_h2c.3mf",
        project_settings={
            "printer_model": "Bambu Lab H2C",
            "printer_settings_id": "Bambu Lab H2C 0.4 nozzle",
            "print_settings_id": "0.20mm Standard @BBL H2C",
            "layer_height": "0.28",
            "wall_loops": "2",
            "sparse_infill_density": "12%",
            "sparse_infill_pattern": "adaptivecubic",
            "brim_type": "outer_only",
            "brim_width": "5",
            "filament_colour": ["#000000"],
            "filament_type": ["PLA"],
            "filament_settings_id": ["Bambu PLA Basic @BBL H2C"],
            "additional_cooling_fan_speed": ["0"],
            "textured_plate_temp": ["60"],
            "different_settings_to_system": [
                "layer_height;brim_type;brim_width",
                "additional_cooling_fan_speed;textured_plate_temp",
            ],
        },
        filament_maps="2",
        min_x=40.0,
        max_x=120.0,
    )
    rep = inspect_3mf(f)
    assert rep["passed"] is True
    assert rep["dual_extruder"] is True
    assert rep["sliced"] is True
    assert rep["plates_count"] == 1
    assert rep["plates"][0]["eta"] == "1h 02m"
    assert rep["plates"][0]["filaments"][0]["nozzle_side"] == "RIGHT"
    assert rep["plates"][0]["gcode_header"]["total_layers"] == 150
    assert rep["geometry"]["exclusion_zone_violations"] == []


def test_h2c_right_nozzle_x_exclusion_zone_violation(tmp_path: Path):
    base_cfg = {
        "printer_model": "Bambu Lab H2C",
        "layer_height": "0.2",
        "filament_colour": ["#000000"],
        "filament_type": ["PLA"],
        "different_settings_to_system": ["", ""],
    }
    # RIGHT nozzle at min_x=12.0 (< 25mm) MUST fail!
    bad = _write_synthetic_3mf(
        tmp_path / "right_viol.3mf",
        project_settings=base_cfg,
        filament_maps="2",
        min_x=12.0,
        max_x=90.0,
    )
    rep_bad = inspect_3mf(bad)
    assert rep_bad["passed"] is False
    viols = rep_bad["geometry"]["exclusion_zone_violations"]
    assert len(viols) == 1
    assert viols[0]["min_x_mm"] == 12.0
    assert viols[0]["limit_mm"] == H2C_LEFT_ONLY_X_MM

    # Same coordinates mapped to LEFT nozzle (filament_maps="1") MUST pass!
    ok_left = _write_synthetic_3mf(
        tmp_path / "left_ok.3mf",
        project_settings=base_cfg,
        filament_maps="1",
        min_x=12.0,
        max_x=90.0,
    )
    rep_ok = inspect_3mf(ok_left)
    assert rep_ok["passed"] is True
    assert rep_ok["geometry"]["exclusion_zone_violations"] == []


def test_gui_reset_audit_and_non_unit_scale_and_unsliced(tmp_path: Path):
    f = _write_synthetic_3mf(
        tmp_path / "gui_reset_risk.3mf",
        project_settings={
            "printer_model": "Bambu Lab H2C",
            "layer_height": "0.28",
            "brim_type": "outer_only",
            "filament_colour": ["#000000"],
            "filament_type": ["PLA"],
            "additional_cooling_fan_speed": ["0"],
            "different_settings_to_system": ["", ""],
        },
        scale_x=1.25,
        include_slice_info=False,
    )
    rep = inspect_3mf(f)
    assert rep["passed"] is False
    assert rep["sliced"] is False
    joined_issues = "\n".join(rep["issues"])
    assert "layer_height=0.28" in joined_issues
    assert "brim_type=outer_only" in joined_issues
    assert "additional_cooling_fan_speed=0" in joined_issues
    assert "NOT sliced" in joined_issues
    assert len(rep["geometry"]["non_unit_scales"]) == 1


@pytest.mark.skipif(not SCRATCH_RISER_DIR.is_dir(), reason="workspace H2C riser .3mf fixtures not present")
def test_real_h2c_riser_3mf_files():
    plate3 = SCRATCH_RISER_DIR / "Plate3_Middle_Right_Black_RIGHT_h2c.3mf"
    if plate3.is_file():
        rep = inspect_3mf(plate3)
        assert rep["dual_extruder"] is True
        assert rep["sliced"] is True
        assert rep["plates_count"] == 1
        assert rep["settings"]["layer_height"] == "0.28"
        assert rep["plates"][0]["filament_maps"] == "2 2 2"
        assert rep["plates"][0]["weight_g"] > 400.0
        assert rep["plates"][0]["x_bounds_mm"]["min_x"] >= H2C_LEFT_ONLY_X_MM
        assert rep["passed"] is True

    unsliced = SCRATCH_RISER_DIR / "H2C_DP_Riser_CORE_AMS_OptionA_in.3mf"
    if unsliced.is_file():
        rep_u = inspect_3mf(unsliced)
        assert rep_u["sliced"] is False
        assert rep_u["passed"] is False
