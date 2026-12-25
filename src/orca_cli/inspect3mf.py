"""Pure-offline stdlib .3mf analyzer for OrcaSlicer projects."""

from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from orca_cli.output import format_duration

NS_3MF = {
    "m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02",
    "p": "http://schemas.microsoft.com/3dmanufacturing/production/2015/06",
}
P_PATH_ATTR = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}path"

# Bambu Lab H2C dual-extruder bed: X < 25 mm is Left-nozzle-only (unreachable by Right nozzle).
H2C_LEFT_ONLY_X_MM = 25.0

CRITICAL_PROCESS_KEYS = (
    "layer_height",
    "initial_layer_print_height",
    "wall_loops",
    "sparse_infill_density",
    "sparse_infill_pattern",
    "enable_support",
    "support_type",
    "support_interface_filament",
    "support_top_z_distance",
    "brim_type",
    "brim_width",
    "elefant_foot_compensation",
    "initial_layer_line_width",
)

CRITICAL_FILAMENT_KEYS = (
    "additional_cooling_fan_speed",
    "close_fan_the_first_x_layers",
    "textured_plate_temp",
    "textured_plate_temp_initial_layer",
)


def _parse_3mf_transform(raw: str | None) -> list[list[float]]:
    """Parse a 3MF 12-float affine matrix string into a 4x4 row-vector-compatible matrix.

    3MF stores 12 numbers: m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32
    where p' = [x, y, z, 1] * M:
      x' = x*m00 + y*m10 + z*m20 + m30
      y' = x*m01 + y*m11 + z*m21 + m31
      z' = x*m02 + y*m12 + z*m22 + m32
    """
    if not raw:
        return [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ]
    vals = [float(x) for x in raw.split()]
    if len(vals) != 12:
        raise ValueError(f"Expected 12 transform floats, got {len(vals)}")
    return [
        [vals[0], vals[1], vals[2], 0.0],
        [vals[3], vals[4], vals[5], 0.0],
        [vals[6], vals[7], vals[8], 0.0],
        [vals[9], vals[10], vals[11], 1.0],
    ]


def _matmul4(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    out = [[0.0] * 4 for _ in range(4)]
    for i in range(4):
        for j in range(4):
            out[i][j] = (
                a[i][0] * b[0][j]
                + a[i][1] * b[1][j]
                + a[i][2] * b[2][j]
                + a[i][3] * b[3][j]
            )
    return out


def _transform_point(m: list[list[float]], x: float, y: float, z: float) -> tuple[float, float, float]:
    return (
        x * m[0][0] + y * m[1][0] + z * m[2][0] + m[3][0],
        x * m[0][1] + y * m[1][1] + z * m[2][1] + m[3][1],
        x * m[0][2] + y * m[1][2] + z * m[2][2] + m[3][2],
    )


def _scale_from_matrix(m: list[list[float]]) -> tuple[float, float, float]:
    """Compute per-axis scale magnitudes from a 3MF transform matrix."""
    sx = math.sqrt(m[0][0] ** 2 + m[0][1] ** 2 + m[0][2] ** 2)
    sy = math.sqrt(m[1][0] ** 2 + m[1][1] ** 2 + m[1][2] ** 2)
    sz = math.sqrt(m[2][0] ** 2 + m[2][1] ** 2 + m[2][2] ** 2)
    return (round(sx, 3), round(sy, 3), round(sz, 3))


def _mesh_local_bbox(mesh_elem: ET.Element) -> tuple[float, float, float, float, float, float] | None:
    """Compute local axis-aligned bounding box from a `<mesh><vertices>` element."""
    verts = mesh_elem.find("m:vertices", NS_3MF)
    if verts is None:
        return None
    min_x = min_y = min_z = math.inf
    max_x = max_y = max_z = -math.inf
    count = 0
    for v in verts:
        a = v.attrib
        if "x" not in a:
            continue
        vx = float(a["x"])
        vy = float(a["y"])
        vz = float(a["z"])
        if vx < min_x:
            min_x = vx
        if vx > max_x:
            max_x = vx
        if vy < min_y:
            min_y = vy
        if vy > max_y:
            max_y = vy
        if vz < min_z:
            min_z = vz
        if vz > max_z:
            max_z = vz
        count += 1
    if count == 0:
        return None
    return (min_x, max_x, min_y, max_y, min_z, max_z)


def _bbox_corners(bbox: tuple[float, float, float, float, float, float]) -> list[tuple[float, float, float]]:
    x0, x1, y0, y1, z0, z1 = bbox
    return [
        (x0, y0, z0), (x0, y0, z1), (x0, y1, z0), (x0, y1, z1),
        (x1, y0, z0), (x1, y0, z1), (x1, y1, z0), (x1, y1, z1),
    ]


def _extract_geometry_bounds(zf: zipfile.ZipFile) -> dict[str, Any]:
    """Extract per-build-item scale and approximate world bounding boxes from 3D/*.model files."""
    names = set(zf.namelist())
    if "3D/3dmodel.model" not in names:
        return {"items": [], "non_unit_scales": []}

    root = ET.fromstring(zf.read("3D/3dmodel.model"))
    # Cache local bboxes of objects keyed by (zip_entry, object_id)
    local_bbox_cache: dict[tuple[str, str], tuple[float, float, float, float, float, float] | None] = {}
    parsed_submodels: dict[str, ET.Element] = {"3D/3dmodel.model": root}

    def _get_model_root(entry: str) -> ET.Element | None:
        norm = entry.lstrip("/")
        if norm in parsed_submodels:
            return parsed_submodels[norm]
        if norm not in names:
            return None
        parsed_submodels[norm] = ET.fromstring(zf.read(norm))
        return parsed_submodels[norm]

    def _get_object_elem(entry: str, obj_id: str) -> ET.Element | None:
        mroot = _get_model_root(entry)
        if mroot is None:
            return None
        res = mroot.find("m:resources", NS_3MF)
        if res is None:
            return None
        for obj in res.findall("m:object", NS_3MF):
            if obj.attrib.get("id") == obj_id:
                return obj
        return None

    def _world_bbox_for_object(
        entry: str,
        obj_id: str,
        matrix: list[list[float]],
        depth: int = 0,
    ) -> tuple[float, float, float, float, float, float] | None:
        if depth > 6:
            return None
        obj = _get_object_elem(entry, obj_id)
        if obj is None:
            return None

        min_x = min_y = min_z = math.inf
        max_x = max_y = max_z = -math.inf
        found = False

        mesh = obj.find("m:mesh", NS_3MF)
        if mesh is not None:
            key = (entry.lstrip("/"), obj_id)
            if key not in local_bbox_cache:
                local_bbox_cache[key] = _mesh_local_bbox(mesh)
            lb = local_bbox_cache[key]
            if lb is not None:
                for cx, cy, cz in _bbox_corners(lb):
                    tx, ty, tz = _transform_point(matrix, cx, cy, cz)
                    min_x = min(min_x, tx)
                    max_x = max(max_x, tx)
                    min_y = min(min_y, ty)
                    max_y = max(max_y, ty)
                    min_z = min(min_z, tz)
                    max_z = max(max_z, tz)
                found = True

        comps = obj.find("m:components", NS_3MF)
        if comps is not None:
            for comp in comps.findall("m:component", NS_3MF):
                c_id = comp.attrib.get("objectid")
                if not c_id:
                    continue
                c_path = comp.attrib.get(P_PATH_ATTR) or entry
                c_mat = _parse_3mf_transform(comp.attrib.get("transform"))
                combined = _matmul4(c_mat, matrix)
                cb = _world_bbox_for_object(c_path, c_id, combined, depth + 1)
                if cb is not None:
                    min_x = min(min_x, cb[0])
                    max_x = max(max_x, cb[1])
                    min_y = min(min_y, cb[2])
                    max_y = max(max_y, cb[3])
                    min_z = min(min_z, cb[4])
                    max_z = max(max_z, cb[5])
                    found = True

        if not found:
            return None
        return (round(min_x, 2), round(max_x, 2), round(min_y, 2), round(max_y, 2), round(min_z, 2), round(max_z, 2))

    items: list[dict[str, Any]] = []
    non_unit_scales: list[dict[str, Any]] = []
    build = root.find("m:build", NS_3MF)
    if build is not None:
        for it in build.findall("m:item", NS_3MF):
            oid = it.attrib.get("objectid", "")
            printable = it.attrib.get("printable", "1") != "0"
            mat = _parse_3mf_transform(it.attrib.get("transform"))
            scale = _scale_from_matrix(mat)
            if scale != (1.0, 1.0, 1.0):
                non_unit_scales.append({"object_id": oid, "scale": list(scale)})
            bbox = _world_bbox_for_object("3D/3dmodel.model", oid, mat)
            entry_info: dict[str, Any] = {
                "object_id": oid,
                "printable": printable,
                "scale": list(scale),
            }
            if bbox is not None:
                entry_info["bbox_mm"] = {
                    "min_x": bbox[0],
                    "max_x": bbox[1],
                    "min_y": bbox[2],
                    "max_y": bbox[3],
                    "min_z": bbox[4],
                    "max_z": bbox[5],
                    "size_x": round(bbox[1] - bbox[0], 2),
                    "size_y": round(bbox[3] - bbox[2], 2),
                    "size_z": round(bbox[5] - bbox[4], 2),
                }
            items.append(entry_info)

    return {"items": items, "non_unit_scales": non_unit_scales}


def _parse_model_settings(zf: zipfile.ZipFile) -> dict[str, Any]:
    if "Metadata/model_settings.config" not in zf.namelist():
        return {"objects": [], "plates": []}
    root = ET.fromstring(zf.read("Metadata/model_settings.config"))
    objects: list[dict[str, Any]] = []
    for obj in root.findall("object"):
        meta = {m.attrib.get("key", ""): m.attrib.get("value", "") for m in obj.findall("metadata") if "key" in m.attrib}
        face_count = None
        for m in obj.findall("metadata"):
            if "face_count" in m.attrib:
                try:
                    face_count = int(m.attrib["face_count"])
                except ValueError:
                    pass
        parts = []
        for p in obj.findall("part"):
            pmeta = {m.attrib.get("key", ""): m.attrib.get("value", "") for m in p.findall("metadata") if "key" in m.attrib}
            parts.append(
                {
                    "id": p.attrib.get("id"),
                    "subtype": p.attrib.get("subtype"),
                    "name": pmeta.get("name"),
                    "extruder": pmeta.get("extruder"),
                }
            )
        objects.append(
            {
                "id": obj.attrib.get("id"),
                "name": meta.get("name") or (parts[0]["name"] if parts else f"object_{obj.attrib.get('id')}"),
                "extruder": int(meta["extruder"]) if meta.get("extruder", "").isdigit() else None,
                "enable_support": meta.get("enable_support"),
                "support_type": meta.get("support_type"),
                "face_count": face_count,
                "parts": parts,
            }
        )

    plates: list[dict[str, Any]] = []
    for pl in root.findall("plate"):
        pmeta = {m.attrib.get("key", ""): m.attrib.get("value", "") for m in pl.findall("metadata") if "key" in m.attrib}
        insts = []
        for mi in pl.findall("model_instance"):
            imeta = {m.attrib.get("key", ""): m.attrib.get("value", "") for m in mi.findall("metadata") if "key" in m.attrib}
            insts.append(
                {
                    "object_id": imeta.get("object_id"),
                    "instance_id": imeta.get("instance_id"),
                    "identify_id": imeta.get("identify_id"),
                }
            )
        plates.append(
            {
                "index": int(pmeta["plater_id"]) if pmeta.get("plater_id", "").isdigit() else pmeta.get("plater_id"),
                "name": pmeta.get("plater_name", ""),
                "locked": pmeta.get("locked") == "true",
                "instances": insts,
            }
        )
    return {"objects": objects, "plates": plates}


def _parse_gcode_headers(zf: zipfile.ZipFile) -> dict[str, dict[str, Any]]:
    """Parse `; HEADER_BLOCK_START`..`; HEADER_BLOCK_END` from embedded plate G-code files."""
    headers: dict[str, dict[str, Any]] = {}
    for name in sorted(zf.namelist()):
        if not (name.startswith("Metadata/plate_") and name.endswith(".gcode")):
            continue
        m = re.search(r"plate_(\d+)\.gcode$", name)
        plate_key = m.group(1) if m else name
        # Read only the first 16 KiB so huge G-code files stay instant
        with zf.open(name) as fh:
            chunk = fh.read(16384).decode("utf-8", errors="replace")
        info: dict[str, Any] = {"file": name}
        for line in chunk.splitlines():
            if line.startswith("; HEADER_BLOCK_END"):
                break
            if not line.startswith(";"):
                continue
            body = line[1:].strip()
            if body.startswith(("BambuStudio ", "OrcaSlicer ")):
                info["slicer"] = body
            elif "total estimated time:" in body:
                tm = re.search(r"total estimated time:\s*(.+)$", body)
                if tm:
                    info["total_estimated_time"] = tm.group(1).strip()
                mm = re.search(r"model printing time:\s*([^;]+)", body)
                if mm:
                    info["model_printing_time"] = mm.group(1).strip()
            elif body.startswith("total layer number:"):
                val = body.split(":", 1)[1].strip()
                if val.isdigit():
                    info["total_layers"] = int(val)
            elif body.startswith("total filament weight [g]"):
                val = body.split(":", 1)[1].strip()
                try:
                    info["filament_weights_g"] = [float(x.strip()) for x in val.split(",") if x.strip()]
                except ValueError:
                    pass
            elif body.startswith("max_z_height:"):
                try:
                    info["max_z_height_mm"] = float(body.split(":", 1)[1].strip())
                except ValueError:
                    pass
        headers[plate_key] = info
    return headers


def _audit_different_settings(cfg: dict[str, Any], n_filaments: int) -> dict[str, Any]:
    """Audit `different_settings_to_system` to catch OrcaSlicer GUI silent-reset risks."""
    dts = cfg.get("different_settings_to_system")
    issues: list[str] = []
    warnings: list[str] = []

    if not dts or not isinstance(dts, list):
        issues.append(
            "different_settings_to_system is missing: opening this .3mf in GUI may silently reset custom overrides to system defaults."
        )
        return {
            "present": False,
            "process_keys": [],
            "filament_keys": [],
            "issues": issues,
            "warnings": warnings,
        }

    proc_flags = sorted(k for k in (dts[0].split(";") if dts[0] else []) if k)
    fil_flags = [
        sorted(k for k in (s.split(";") if s else []) if k)
        for s in dts[1 : 1 + max(n_filaments, 0)]
    ]
    proc_set = set(proc_flags)

    # Check common high-impact overrides that get silently dropped if unlisted
    lh = str(cfg.get("layer_height", ""))
    if lh and lh not in ("0.2", "0.20") and "layer_height" not in proc_set:
        issues.append(
            f"GUI reset risk: layer_height={lh} is NOT listed in different_settings_to_system[0]."
        )
    if cfg.get("brim_type") == "outer_only" and "brim_type" not in proc_set:
        issues.append(
            "GUI reset risk: brim_type=outer_only is NOT listed in different_settings_to_system[0]."
        )
    aux = cfg.get("additional_cooling_fan_speed")
    if isinstance(aux, list) and any(str(x) == "0" for x in aux):
        if not any("additional_cooling_fan_speed" in fs for fs in fil_flags):
            issues.append(
                "GUI reset risk: additional_cooling_fan_speed=0 is NOT listed in different_settings_to_system[1..]."
            )

    return {
        "present": True,
        "process_keys": proc_flags,
        "filament_keys": fil_flags,
        "issues": issues,
        "warnings": warnings,
    }


def _map_extruder_slot(fmap_tokens: list[str], slot_1based: int, *, dual_left_right: bool = False) -> str:
    """Map `filament_maps` token to extruder label (`LEFT`/`RIGHT` for dual-nozzle, else `EXTRUDER_<n>`)."""
    idx = slot_1based - 1
    if 0 <= idx < len(fmap_tokens):
        tok = fmap_tokens[idx]
        if dual_left_right:
            if tok == "1":
                return "LEFT"
            if tok == "2":
                return "RIGHT"
        return f"EXTRUDER_{tok}"
    return "UNKNOWN"


def inspect_3mf(path: str | Path) -> dict[str, Any]:
    """Perform a complete pure-offline inspection of a `.3mf` file."""
    target = Path(path).expanduser().resolve()
    if not target.is_file():
        raise FileNotFoundError(f".3mf file not found: {target}")

    issues: list[str] = []
    warnings: list[str] = []

    with zipfile.ZipFile(target, "r") as zf:
        names = set(zf.namelist())

        # 1. project_settings.config
        cfg: dict[str, Any] = {}
        if "Metadata/project_settings.config" in names:
            cfg = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        else:
            warnings.append("Metadata/project_settings.config missing (plain geometry 3MF, not a slicer project).")

        fil_colours = cfg.get("filament_colour") or []
        fil_types = cfg.get("filament_type") or []
        fil_settings = cfg.get("filament_settings_id") or []
        aux_fans = cfg.get("additional_cooling_fan_speed") or []
        bed_temps = cfg.get("textured_plate_temp") or []
        bed_temps_init = cfg.get("textured_plate_temp_initial_layer") or []
        n_fil = max(len(fil_colours), len(fil_types), len(fil_settings))

        filaments = []
        for i in range(n_fil):
            filaments.append(
                {
                    "slot": i + 1,
                    "color": fil_colours[i] if i < len(fil_colours) else None,
                    "type": fil_types[i] if i < len(fil_types) else None,
                    "preset": fil_settings[i] if i < len(fil_settings) else None,
                    "aux_fan_percent": aux_fans[i] if i < len(aux_fans) else None,
                    "textured_pei_temp": bed_temps[i] if i < len(bed_temps) else None,
                    "textured_pei_initial_temp": bed_temps_init[i] if i < len(bed_temps_init) else None,
                }
            )

        settings_summary = {
            "printer_model": cfg.get("printer_model"),
            "printer_settings_id": cfg.get("printer_settings_id"),
            "print_settings_id": cfg.get("print_settings_id"),
            "nozzle_diameter": cfg.get("nozzle_diameter"),
            "curr_bed_type": cfg.get("curr_bed_type"),
            "layer_height": cfg.get("layer_height"),
            "initial_layer_print_height": cfg.get("initial_layer_print_height"),
            "wall_loops": cfg.get("wall_loops"),
            "sparse_infill_density": cfg.get("sparse_infill_density"),
            "sparse_infill_pattern": cfg.get("sparse_infill_pattern"),
            "enable_support": cfg.get("enable_support"),
            "support_type": cfg.get("support_type"),
            "brim_type": cfg.get("brim_type"),
            "brim_width": cfg.get("brim_width"),
            "aux_fan_speed": aux_fans,
            "textured_plate_temp": bed_temps,
            "textured_plate_temp_initial_layer": bed_temps_init,
        }

        nozzle_diameters = cfg.get("nozzle_diameter")
        is_dual_extruder = isinstance(nozzle_diameters, list) and len(nozzle_diameters) >= 2
        is_h2c = "H2C" in str(cfg.get("printer_model") or "") or "H2C" in str(cfg.get("printer_settings_id") or "")
        use_left_right = is_dual_extruder or is_h2c

        # 2. different_settings_to_system audit
        dts_audit = _audit_different_settings(cfg, n_fil) if cfg else {
            "present": False,
            "process_keys": [],
            "filament_keys": [],
            "issues": [],
            "warnings": [],
        }
        issues.extend(dts_audit["issues"])
        warnings.extend(dts_audit["warnings"])

        # 3. model_settings.config
        model_info = _parse_model_settings(zf)
        obj_by_id = {str(o["id"]): o for o in model_info["objects"]}
        plate_name_by_idx = {str(p["index"]): p["name"] for p in model_info["plates"]}
        plate_objects_by_idx: dict[str, list[str]] = {
            str(p["index"]): [str(inst["object_id"]) for inst in p["instances"] if inst.get("object_id")]
            for p in model_info["plates"]
        }

        # 4. G-code headers
        gcode_headers = _parse_gcode_headers(zf)

        # 5. Geometry bounds & non-unit scale audit
        geom = _extract_geometry_bounds(zf)
        geom_by_obj_id: dict[str, list[dict[str, Any]]] = {}
        for item in geom["items"]:
            geom_by_obj_id.setdefault(str(item["object_id"]), []).append(item)

        if geom["non_unit_scales"]:
            warnings.append(
                f"Non-1.0 object scales detected (verify intentional): {geom['non_unit_scales'][:5]}"
            )

        # 6. slice_info.config
        sliced = "Metadata/slice_info.config" in names
        plates_summary: list[dict[str, Any]] = []
        total_seconds = 0
        total_weight_g = 0.0
        total_by_color: dict[str, float] = {}
        h2c_exclusion_violations: list[dict[str, Any]] = []

        if not sliced:
            issues.append("File is NOT sliced: Metadata/slice_info.config is missing.")
        else:
            si_root = ET.fromstring(zf.read("Metadata/slice_info.config"))
            for pl in si_root.findall("plate"):
                meta = {m.attrib["key"]: m.attrib["value"] for m in pl.findall("metadata") if "key" in m.attrib}
                idx_str = meta.get("index", "?")
                sec = int(float(meta.get("prediction", 0) or 0))
                wt = round(float(meta.get("weight", 0) or 0), 2)
                fmap_str = meta.get("filament_maps", "").strip()
                fmap_tokens = fmap_str.split() if fmap_str else []
                has_switcher = meta.get("has_filament_switcher", "true").lower() != "false"
                outside = meta.get("outside", "false").lower() == "true"
                support_used = meta.get("support_used", "false").lower() == "true"
                slicer_warns = [dict(w.attrib) for w in pl.findall("warning")]

                plate_fils = []
                active_fils = []
                for f in pl.findall("filament"):
                    fid = int(f.attrib.get("id", "1"))
                    col = f.attrib.get("color") or ""
                    used_g = round(float(f.attrib.get("used_g", 0) or 0), 2)
                    used_m = round(float(f.attrib.get("used_m", 0) or 0), 2)
                    side = _map_extruder_slot(fmap_tokens, fid, dual_left_right=use_left_right)
                    rec = {
                        "slot": fid,
                        "type": f.attrib.get("type"),
                        "color": col,
                        "used_g": used_g,
                        "used_m": used_m,
                        "group_id": f.attrib.get("group_id"),
                        "nozzle_side": side,
                    }
                    plate_fils.append(rec)
                    if used_g > 0.05:
                        active_fils.append(rec)
                    if col and used_g > 0:
                        total_by_color[col] = round(total_by_color.get(col, 0.0) + used_g, 2)

                if slicer_warns:
                    blocking_warns = []
                    for sw in slicer_warns:
                        msg = str(sw.get("msg") or "")
                        code = str(sw.get("error_code") or "")
                        # OrcaSlicer emits 1000C001 when PLA Textured PEI bed temp (e.g. 60C anti-warp)
                        # exceeds vitrification temp (45C). Treat <=65C PLA bed temp as advisory warning.
                        if (code == "1000C001" or msg == "bed_temperature_too_high_than_filament") and (
                            settings_summary.get("textured_plate_temp") is not None
                            and all(
                                (float(t) <= 65.0)
                                for t in (
                                    settings_summary["textured_plate_temp"]
                                    if isinstance(settings_summary["textured_plate_temp"], list)
                                    else [settings_summary["textured_plate_temp"]]
                                )
                                if str(t).replace(".", "", 1).isdigit()
                            )
                        ):
                            warnings.append(
                                f"Plate {idx_str} advisory slicer warning ({code}): {msg} "
                                f"(textured_plate_temp={settings_summary.get('textured_plate_temp')}C <= 65C)."
                            )
                        else:
                            blocking_warns.append(sw)
                    if blocking_warns:
                        issues.append(f"Plate {idx_str} has {len(blocking_warns)} slicer warning(s): {blocking_warns}")
                if outside:
                    issues.append(f"Plate {idx_str} has objects outside the build volume (`outside=true`).")
                if len(active_fils) > 1 and not has_switcher:
                    warnings.append(
                        f"Plate {idx_str} is multicolor ({len(active_fils)} active slots) sliced with "
                        f"has_filament_switcher=false: real GUI ETA with filament changes may be higher."
                    )

                # H2C X < 25mm Left-only exclusion zone check for objects on this plate
                plate_obj_ids = plate_objects_by_idx.get(idx_str) or list(geom_by_obj_id.keys())
                # If single-plate file and model_settings plate didn't map all items, check all printable items
                if len(si_root.findall("plate")) == 1 and not plate_objects_by_idx.get(idx_str):
                    plate_obj_ids = list(geom_by_obj_id.keys())

                plate_min_x: float | None = None
                plate_max_x: float | None = None
                active_right_only = bool(active_fils) and all(f["nozzle_side"] == "RIGHT" for f in active_fils)
                any_right = any(f["nozzle_side"] == "RIGHT" for f in active_fils)

                for oid in set(plate_obj_ids):
                    obj_meta = obj_by_id.get(oid, {})
                    obj_ext = obj_meta.get("extruder")
                    obj_side = _map_extruder_slot(fmap_tokens, obj_ext, dual_left_right=use_left_right) if obj_ext else (
                        "RIGHT" if active_right_only else ("RIGHT" if any_right else "LEFT")
                    )
                    for gitem in geom_by_obj_id.get(oid, []):
                        if not gitem.get("printable", True):
                            continue
                        bb = gitem.get("bbox_mm")
                        if not bb:
                            continue
                        plate_min_x = bb["min_x"] if plate_min_x is None else min(plate_min_x, bb["min_x"])
                        plate_max_x = bb["max_x"] if plate_max_x is None else max(plate_max_x, bb["max_x"])
                        if is_h2c and obj_side == "RIGHT" and bb["min_x"] < H2C_LEFT_ONLY_X_MM:
                            viol = {
                                "plate": idx_str,
                                "object_id": oid,
                                "object_name": obj_meta.get("name", f"object_{oid}"),
                                "nozzle_side": obj_side,
                                "min_x_mm": bb["min_x"],
                                "limit_mm": H2C_LEFT_ONLY_X_MM,
                            }
                            h2c_exclusion_violations.append(viol)
                            issues.append(
                                f"Dual-nozzle exclusion zone violation on Plate {idx_str}: "
                                f"'{viol['object_name']}' mapped to RIGHT nozzle has min_x={bb['min_x']}mm "
                                f"(< {H2C_LEFT_ONLY_X_MM}mm Left-only zone)."
                            )

                total_seconds += sec
                total_weight_g = round(total_weight_g + wt, 2)
                plates_summary.append(
                    {
                        "index": int(idx_str) if idx_str.isdigit() else idx_str,
                        "name": plate_name_by_idx.get(idx_str, ""),
                        "prediction_seconds": sec,
                        "eta": format_duration(sec),
                        "weight_g": wt,
                        "filament_maps": fmap_str,
                        "has_filament_switcher": has_switcher,
                        "outside": outside,
                        "support_used": support_used,
                        "active_filaments": len(active_fils),
                        "filaments": plate_fils,
                        "slicer_warnings": slicer_warns,
                        "x_bounds_mm": (
                            {"min_x": plate_min_x, "max_x": plate_max_x}
                            if plate_min_x is not None
                            else None
                        ),
                        "gcode_header": gcode_headers.get(idx_str),
                    }
                )

        # 7. Anti-warp heuristic for large PLA prints with high aux fan / low textured bed temp
        has_pla = any("PLA" in str(t).upper() for t in fil_types)
        max_footprint = 0.0
        for item in geom["items"]:
            bb = item.get("bbox_mm")
            if bb:
                max_footprint = max(max_footprint, bb["size_x"], bb["size_y"])
        if has_pla and max_footprint >= 150.0:
            if any(str(x).isdigit() and int(str(x)) > 0 for x in aux_fans):
                warnings.append(
                    f"Anti-warp advisory: large PLA part ({max_footprint:.0f}mm) has Aux Fan > 0% ({aux_fans}); "
                    f"consider lowering or disabling Aux Fan to reduce corner lifting."
                )
            if any(str(t).isdigit() and int(str(t)) < 60 for t in bed_temps):
                warnings.append(
                    f"Anti-warp advisory: large PLA part ({max_footprint:.0f}mm) has Textured PEI temp < 60C ({bed_temps})."
                )

    return {
        "file": str(target),
        "filename": target.name,
        "size_bytes": target.stat().st_size,
        "sliced": sliced,
        "dual_extruder": use_left_right,
        "settings": settings_summary,
        "filaments": filaments,
        "plates_count": len(plates_summary) if sliced else len(model_info["plates"]),
        "objects_count": len(model_info["objects"]),
        "total_prediction_seconds": total_seconds,
        "total_eta": format_duration(total_seconds) if sliced else None,
        "total_weight_g": total_weight_g if sliced else None,
        "total_weight_by_color_g": total_by_color,
        "plates": plates_summary,
        "objects": model_info["objects"],
        "geometry": {
            "items_count": len(geom["items"]),
            "max_footprint_mm": round(max_footprint, 2),
            "non_unit_scales": geom["non_unit_scales"],
            "exclusion_zone_violations": h2c_exclusion_violations,
        },
        "different_settings_to_system_audit": dts_audit,
        "gcode_files": sorted(gcode_headers.keys()),
        "issues": issues,
        "warnings": warnings,
        "passed": len(issues) == 0,
    }


def format_inspect_human(report: dict[str, Any]) -> str:
    """Format an `inspect_3mf` report for readable terminal output."""
    s = report["settings"]
    lines = [
        f"=== 3MF INSPECT: {report['filename']} ===",
        f"Printer:  {s.get('printer_settings_id') or s.get('printer_model') or 'Unknown'}",
        f"Process:  {s.get('print_settings_id') or 'Unknown'} | lh={s.get('layer_height')} | walls={s.get('wall_loops')} | infill={s.get('sparse_infill_density')} {s.get('sparse_infill_pattern')}",
        f"Adhesion: bed={s.get('curr_bed_type')} temp={s.get('textured_plate_temp')} aux_fan={s.get('aux_fan_speed')} brim={s.get('brim_type')}({s.get('brim_width')})",
        f"Summary:  sliced={report['sliced']} | plates={report['plates_count']} | objects={report['objects_count']} | ETA={report['total_eta']} | weight={report['total_weight_g']}g",
    ]
    dts = report["different_settings_to_system_audit"]
    lines.append(
        f"GUI Audit: different_settings_to_system present={dts['present']} (proc={len(dts['process_keys'])}, fil={[len(x) for x in dts['filament_keys']]})"
    )
    for pl in report["plates"]:
        xb = pl.get("x_bounds_mm")
        x_str = f" | X=[{xb['min_x']:.1f}..{xb['max_x']:.1f}]mm" if xb else ""
        lines.append(
            f"  Plate {pl['index']}: {pl['eta']:>7s} | {pl['weight_g']:6.1f}g | maps=[{pl['filament_maps']}] | active={pl['active_filaments']}{x_str}"
        )
        for f in pl["filaments"]:
            if f["used_g"] > 0:
                lines.append(f"    Slot {f['slot']} ({f['color']} {f['type'] or ''}) -> {f['nozzle_side']:5s}: {f['used_g']:6.1f}g")
    if report["issues"]:
        lines.append("Issues:")
        for i in report["issues"]:
            lines.append(f"  [FAIL] {i}")
    else:
        lines.append("Result: PASS (0 blocking issues)")
    return "\n".join(lines)
