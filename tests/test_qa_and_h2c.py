"""Tests for H2C read-only safety invariants and QA live-H2C cross-checking."""

from __future__ import annotations

import pytest

from orca_cli.h2c import _redact_error, parse_ams_units, parse_nozzles, run_bambu_readonly
from orca_cli.qa import crosscheck_live_h2c


def test_bambu_readonly_refuses_mutating_commands():
    with pytest.raises(ValueError, match="Refused non-read-only"):
        run_bambu_readonly(["print", "start", "foo.3mf"])
    with pytest.raises(ValueError, match="Refused non-read-only"):
        run_bambu_readonly(["printer", "stop"])


def test_credential_redaction(monkeypatch):
    monkeypatch.setenv("BAMBU_ACCESS_CODE", "99887766")
    cleaned = _redact_error("auth failed using 99887766 on printer")
    assert "99887766" not in cleaned
    assert "[REDACTED]" in cleaned


def test_parse_nozzles_and_ams_and_qa_crosscheck():
    raw_print = {
        "gcode_state": "FINISH",
        "print_error": 0,
        "device": {
            "nozzle": {
                "info": [
                    {"id": 0, "diameter": 0.4, "type": "HS01", "color_m": "000000FF"},
                    {"id": 1, "diameter": 0.4, "type": "HS01", "color_m": "FF9016FF"},
                    {"id": 2, "diameter": 0.4, "type": "HH01", "color_m": "00000000"},
                ]
            }
        },
        "ams": {
            "ams": [
                {
                    "id": "0",
                    "temp": "22.0",
                    "humidity": "2",
                    "humidity_raw": "30",
                    "tray": [
                        {
                            "id": "0",
                            "tray_type": "PLA",
                            "tray_sub_brands": "PLA Basic",
                            "tray_color": "000000FF",
                            "remain": 50,
                            "tray_weight": "1000",
                        },
                        {
                            "id": "1",
                            "tray_type": "PLA",
                            "tray_sub_brands": "PLA Basic",
                            "tray_color": "FF9016FF",
                            "remain": 10,
                            "tray_weight": "1000",
                        },
                    ],
                }
            ]
        },
    }
    nozzles = parse_nozzles(raw_print)
    assert nozzles["standard_04_hs01_count"] == 2
    assert nozzles["high_flow_04_hh01_count"] == 1

    ams = parse_ams_units(raw_print)
    assert ams["units_count"] == 1
    assert ams["loaded_trays_count"] == 2
    assert ams["loaded_trays"][0]["slot"] == "AMS1-A"
    assert ams["loaded_trays"][0]["estimated_remaining_g"] == 500.0

    h2c_status = {
        "state": "FINISH",
        "print_error": 0,
        "nozzles": nozzles,
        "ams": ams,
    }

    # Case 1: Sufficient Black filament (need 300g, have 500g) -> passes with HH01 advisory warning
    ok_xc = crosscheck_live_h2c({"total_weight_by_color_g": {"#000000": 300.0}}, h2c_status)
    assert ok_xc["issues"] == []
    assert any("HH01" in w for w in ok_xc["warnings"])

    # Case 2: Insufficient Orange filament (need 250g, have 100g) -> blocking issue!
    low_xc = crosscheck_live_h2c({"total_weight_by_color_g": {"#FF9016": 250.0}}, h2c_status)
    assert any("Insufficient AMS filament" in i for i in low_xc["issues"])

    # Case 3: Active printer error -> blocking issue!
    err_status = dict(h2c_status, print_error=50331651)
    err_xc = crosscheck_live_h2c({"total_weight_by_color_g": {"#000000": 50.0}}, err_status)
    assert any("print_error=50331651" in i for i in err_xc["issues"])
