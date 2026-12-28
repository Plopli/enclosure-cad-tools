#!/usr/bin/env python3
"""Gate 1: Headless Bambu Studio CLI slicer verification for .3mf print plates.

Auto-locates Bambu Studio (`BAMBU_STUDIO_CLI` env var or standard install paths),
slices every plate headlessly into a `.gcode.3mf`, parses `result.json`,
`Metadata/slice_info.config`, and `Metadata/plate_*.gcode`, and asserts:
  1. Exit code 0, zero floating-region / empty-layer / out-of-bounds / collision errors.
  2. Zero support extrusions (`support_used == false`, `support_weight == 0`, zero
     `; FEATURE: Support` / `; TYPE:Support` extrusion moves) unless `--allow-supports`.
  3. Critical override survival (wall loops, filament flow ratio, and per-object
     brim presence/absence matching `Metadata/model_settings.config`).

All recorded report paths are portable (relative POSIX or basename) so no local user
home directories leak into committed JSON reports.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any


_FLOAT_RE = re.compile(r"([XYZEIJF])([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)")
_BAD_WARNING_TOKENS = (
    "floating",
    "empty layer",
    "out of bounds",
    "outside",
    "collision",
    "collide",
    "conflict",
    "non-manifold",
    "nonmanifold",
    "faulty",
    "error",
)


def _portable_path(raw_path: str | Path, base_dir: Path | None = None) -> str:
    """Return a relative POSIX path (or basename fallback) without user home prefixes."""
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        return candidate.as_posix()
    if base_dir is not None:
        try:
            return candidate.resolve().relative_to(base_dir.resolve()).as_posix()
        except ValueError:
            pass
    try:
        return candidate.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return candidate.name


def find_bambu_studio_cli() -> Path:
    """Locate the local Bambu Studio CLI executable or raise FileNotFoundError."""
    env_override = os.environ.get("BAMBU_STUDIO_CLI", "").strip()
    if env_override:
        cand = Path(env_override)
        if cand.is_file():
            return cand.resolve()
        raise FileNotFoundError(
            f"BAMBU_STUDIO_CLI is set to {env_override!r}, but that file does not exist."
        )

    candidates: list[Path] = []
    if sys.platform == "win32":
        for env_var, sub in (
            ("ProgramFiles", Path("Bambu Studio") / "bambu-studio.exe"),
            ("ProgramFiles", Path("BambuStudio") / "bambu-studio.exe"),
            ("ProgramFiles(x86)", Path("Bambu Studio") / "bambu-studio.exe"),
            ("LOCALAPPDATA", Path("Programs") / "Bambu Studio" / "bambu-studio.exe"),
        ):
            root = os.environ.get(env_var)
            if root:
                candidates.append(Path(root) / sub)
        for cmd in ("bambu-studio.exe", "bambu-studio"):
            found = shutil.which(cmd)
            if found:
                candidates.append(Path(found))
    elif sys.platform == "darwin":
        candidates.extend([
            Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"),
            Path("/Applications/Bambu Studio.app/Contents/MacOS/BambuStudio"),
        ])
        found = shutil.which("bambu-studio")
        if found:
            candidates.append(Path(found))
    else:
        for cmd in ("bambu-studio", "bambu-studio-cli", "BambuStudio"):
            found = shutil.which(cmd)
            if found:
                candidates.append(Path(found))
        candidates.extend([
            Path("/usr/bin/bambu-studio"),
            Path("/usr/local/bin/bambu-studio"),
        ])

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()

    checked = ", ".join(str(p) for p in candidates) if candidates else "<none>"
    raise FileNotFoundError(
        "Unable to locate Bambu Studio CLI binary. "
        "Install Bambu Studio or set BAMBU_STUDIO_CLI to the executable path. "
        f"Checked: {checked}"
    )


def _parse_int(val: Any, default: int | None = None) -> int | None:
    if val is None or val == "":
        return default
    try:
        return int(round(float(str(val).strip())))
    except ValueError:
        return default


def _parse_float_list(raw: Any) -> list[float]:
    if raw is None:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        items = [s.strip() for s in str(raw).split(",") if s.strip()]
    out: list[float] = []
    for item in items:
        try:
            out.append(float(item))
        except ValueError:
            pass
    return out


def _as_bool(val: Any) -> bool:
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def inspect_input_3mf(path_3mf: Path) -> dict[str, Any]:
    """Extract project settings and per-object/per-plate metadata from an input `.3mf`."""
    project_cfg: dict[str, Any] = {}
    objects: dict[str, dict[str, Any]] = {}
    plates: dict[int, list[dict[str, str]]] = {}

    with zipfile.ZipFile(path_3mf, "r") as zf:
        names = set(zf.namelist())
        if "Metadata/project_settings.config" in names:
            project_cfg = json.loads(
                zf.read("Metadata/project_settings.config").decode("utf-8", errors="replace")
            )
        if "Metadata/model_settings.config" in names:
            xml_bytes = zf.read("Metadata/model_settings.config")
            root = ET.fromstring(xml_bytes)
            for obj_el in root.findall("object"):
                oid = obj_el.attrib.get("id", "")
                meta: dict[str, str] = {}
                for md in obj_el.findall("metadata"):
                    k = md.attrib.get("key")
                    if k is not None:
                        meta[k] = md.attrib.get("value", "")
                objects[oid] = {
                    "object_id": oid,
                    "name": meta.get("name", f"object_{oid}"),
                    "brim_type": meta.get("brim_type", "").strip().lower() or None,
                    "brim_width": meta.get("brim_width"),
                    "wall_loops": _parse_int(meta.get("wall_loops")),
                    "extruder": _parse_int(meta.get("extruder")),
                }
            for plate_el in root.findall("plate"):
                pmeta: dict[str, str] = {}
                for md in plate_el.findall("metadata"):
                    k = md.attrib.get("key")
                    if k is not None:
                        pmeta[k] = md.attrib.get("value", "")
                pidx = _parse_int(pmeta.get("plater_id"), 1) or 1
                insts: list[dict[str, str]] = []
                for inst in plate_el.findall("model_instance"):
                    imeta = {
                        md.attrib.get("key", ""): md.attrib.get("value", "")
                        for md in inst.findall("metadata")
                    }
                    insts.append({
                        "object_id": imeta.get("object_id", ""),
                        "instance_id": imeta.get("instance_id", "0"),
                        "identify_id": imeta.get("identify_id", ""),
                    })
                plates[pidx] = insts

    global_brim = str(project_cfg.get("brim_type", "no_brim")).strip().lower() or "no_brim"
    global_brim_w = float(project_cfg.get("brim_width", 0) or 0)
    ftypes_raw = project_cfg.get("filament_type", [])
    ftypes = [str(f).strip().upper() for f in ftypes_raw] if isinstance(ftypes_raw, list) else []

    return {
        "wall_loops": _parse_int(project_cfg.get("wall_loops")),
        "wall_generator": str(project_cfg.get("wall_generator", "")).strip(),
        "filament_types": ftypes,
        "filament_flow_ratio": _parse_float_list(project_cfg.get("filament_flow_ratio")),
        "brim_type": global_brim,
        "brim_width": global_brim_w,
        "enable_support": _as_bool(project_cfg.get("enable_support", "0")),
        "sparse_infill_density": str(project_cfg.get("sparse_infill_density", "")).strip(),
        "different_settings_to_system": project_cfg.get("different_settings_to_system", []),
        "objects": objects,
        "plates": plates,
    }


def _parse_gcode_config_and_stats(gcode_text: str) -> dict[str, Any]:
    """Parse config block, feature extrusion counts, layers, and Layer 1 per-object XY points."""
    config_kv: dict[str, str] = {}
    in_cfg = False
    relative_e = True
    cur_x = 0.0
    cur_y = 0.0
    cur_z = 0.0
    cur_e = 0.0
    layer_count = 0
    in_layer = False
    feature = ""
    current_obj_id = ""
    support_extrusion_lines = 0
    total_extrusion_lines = 0
    layer1_brim_pts: list[tuple[float, float]] = []
    layer1_wall_pts_by_obj: dict[str, list[tuple[float, float]]] = {}
    layer1_brim_count_by_obj: dict[str, int] = {}
    feature_counts: dict[str, int] = {}

    for raw in gcode_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == "; CONFIG_BLOCK_START":
            in_cfg = True
            continue
        if line == "; CONFIG_BLOCK_END":
            in_cfg = False
            continue
        if in_cfg:
            if line.startswith(";") and "=" in line:
                body = line[1:].strip()
                key, _, val = body.partition("=")
                config_kv[key.strip()] = val.strip()
            continue

        if line.startswith("; CHANGE_LAYER") or line.startswith("; LAYER_CHANGE"):
            layer_count += 1
            in_layer = True
            continue
        if line.startswith("; Z_HEIGHT:") or line.startswith("; Z:"):
            try:
                cur_z = float(line.split(":", 1)[1].strip())
            except ValueError:
                pass
            continue
        if line.startswith("; FEATURE:") or line.startswith("; TYPE:") or line.startswith(";TYPE:"):
            feature = line.split(":", 1)[1].strip()
            continue
        if line.startswith("; OBJECT_ID:"):
            current_obj_id = line.split(":", 1)[1].strip()
            continue
        if line.startswith(";"):
            continue

        # Strip inline comment
        if ";" in line:
            line = line.split(";", 1)[0].strip()
            if not line:
                continue

        if line.startswith("M82"):
            relative_e = False
            continue
        if line.startswith("M83"):
            relative_e = True
            continue
        if line.startswith("G92"):
            for axis, val in _FLOAT_RE.findall(line[3:]):
                if axis == "E":
                    cur_e = float(val)
            continue

        if not (line.startswith("G0 ") or line.startswith("G1 ") or line.startswith("G2 ") or line.startswith("G3 ")):
            continue

        cmd = line[:2]
        params = {axis: float(val) for axis, val in _FLOAT_RE.findall(line[2:])}
        new_x = params.get("X", cur_x)
        new_y = params.get("Y", cur_y)
        new_z = params.get("Z", cur_z)
        if "E" in params:
            e_val = params["E"]
            e_delta = e_val if relative_e else (e_val - cur_e)
            cur_e = cur_e + e_val if relative_e else e_val
        else:
            e_delta = 0.0

        is_extruding = in_layer and e_delta > 1e-6 and feature.lower() != "custom"
        if is_extruding:
            total_extrusion_lines += 1
            feat_low = feature.lower()
            feature_counts[feature] = feature_counts.get(feature, 0) + 1
            if "support" in feat_low:
                support_extrusion_lines += 1

            # Record Layer 1 points for per-object brim verification
            if layer_count == 1 or (in_layer and 0.0 < new_z <= 0.35 and layer_count <= 2):
                if layer_count == 1:
                    if cmd in ("G2", "G3") and ("I" in params or "J" in params):
                        cx = cur_x + params.get("I", 0.0)
                        cy = cur_y + params.get("J", 0.0)
                        r = math.hypot(cur_x - cx, cur_y - cy)
                        a0 = math.atan2(cur_y - cy, cur_x - cx)
                        a1 = math.atan2(new_y - cy, new_x - cx)
                        if cmd == "G2":
                            if a1 >= a0:
                                a1 -= 2.0 * math.pi
                        else:
                            if a1 <= a0:
                                a1 += 2.0 * math.pi
                        steps = 8
                        sample_pts = [
                            (
                                cx + r * math.cos(a0 + (a1 - a0) * k / steps),
                                cy + r * math.sin(a0 + (a1 - a0) * k / steps),
                            )
                            for k in range(steps + 1)
                        ]
                    else:
                        sample_pts = [(cur_x, cur_y), (new_x, new_y)]

                    if feat_low == "brim":
                        layer1_brim_pts.extend(sample_pts)
                        if current_obj_id:
                            layer1_brim_count_by_obj[current_obj_id] = (
                                layer1_brim_count_by_obj.get(current_obj_id, 0) + 1
                            )
                    elif feat_low in ("outer wall", "inner wall") and current_obj_id:
                        layer1_wall_pts_by_obj.setdefault(current_obj_id, []).extend(sample_pts)

        cur_x, cur_y, cur_z = new_x, new_y, new_z

    return {
        "layer_count": layer_count,
        "config": config_kv,
        "total_extrusion_lines": total_extrusion_lines,
        "support_extrusion_lines": support_extrusion_lines,
        "feature_counts": feature_counts,
        "layer1_brim_pts": layer1_brim_pts,
        "layer1_wall_pts_by_obj": layer1_wall_pts_by_obj,
        "layer1_brim_count_by_obj": layer1_brim_count_by_obj,
    }


def _min_point_distance(
    pts_a: list[tuple[float, float]],
    pts_b: list[tuple[float, float]],
) -> float:
    """Compute minimum Euclidean distance between two 2D point lists."""
    if not pts_a or not pts_b:
        return float("inf")
    try:
        import numpy as np

        a = np.asarray(pts_a, dtype=np.float64)
        b = np.asarray(pts_b, dtype=np.float64)
        # Subsample symmetrically if extremely dense to keep check fast and bounded
        if len(a) > 2500:
            a = a[:: max(1, len(a) // 2500)]
        if len(b) > 2500:
            b = b[:: max(1, len(b) // 2500)]
        # Pre-filter B by expanded bbox of A for speed
        pad = 5.0
        amin = a.min(axis=0) - pad
        amax = a.max(axis=0) + pad
        mask = (b[:, 0] >= amin[0]) & (b[:, 0] <= amax[0]) & (b[:, 1] >= amin[1]) & (b[:, 1] <= amax[1])
        b_near = b[mask]
        if len(b_near) == 0:
            return float("inf")
        best_sq = float("inf")
        chunk = 256
        for i in range(0, len(a), chunk):
            diff = a[i : i + chunk, None, :] - b_near[None, :, :]
            d2 = float(np.min(np.sum(diff * diff, axis=2)))
            if d2 < best_sq:
                best_sq = d2
        return math.sqrt(best_sq)
    except Exception:
        best_sq = float("inf")
        step_a = max(1, len(pts_a) // 800)
        step_b = max(1, len(pts_b) // 800)
        for ax, ay in pts_a[::step_a]:
            for bx, by in pts_b[::step_b]:
                d2 = (ax - bx) ** 2 + (ay - by) ** 2
                if d2 < best_sq:
                    best_sq = d2
        return math.sqrt(best_sq)


def _parse_slice_info(xml_bytes: bytes) -> list[dict[str, Any]]:
    """Parse `Metadata/slice_info.config` plates, filaments, support flags, and objects."""
    root = ET.fromstring(xml_bytes)
    plates: list[dict[str, Any]] = []
    for plate_el in root.findall("plate"):
        meta: dict[str, str] = {}
        for md in plate_el.findall("metadata"):
            k = md.attrib.get("key")
            if k is not None:
                meta[k] = md.attrib.get("value", "")
        objects = [
            {
                "identify_id": el.attrib.get("identify_id", ""),
                "name": el.attrib.get("name", ""),
                "skipped": _as_bool(el.attrib.get("skipped", "false")),
            }
            for el in plate_el.findall("object")
        ]
        filaments = [
            {
                "id": el.attrib.get("id", ""),
                "type": el.attrib.get("type", ""),
                "used_m": float(el.attrib.get("used_m", "0") or 0),
                "used_g": float(el.attrib.get("used_g", "0") or 0),
                "used_for_object": _as_bool(el.attrib.get("used_for_object", "false")),
                "used_for_support": _as_bool(el.attrib.get("used_for_support", "false")),
            }
            for el in plate_el.findall("filament")
        ]
        support_weight = float(meta.get("support_weight", "0") or 0)
        plates.append({
            "index": _parse_int(meta.get("index"), 1) or 1,
            "prediction_sec": float(meta.get("prediction", "0") or 0),
            "weight_g": float(meta.get("weight", "0") or 0),
            "outside": _as_bool(meta.get("outside", "false")),
            "support_used": _as_bool(meta.get("support_used", "false")),
            "support_material_on_wipe_tower": _as_bool(
                meta.get("support_material_on_wipe_tower", "false")
            ),
            "support_weight_g": support_weight,
            "objects": objects,
            "filaments": filaments,
        })
    return plates


def verify_single_3mf(
    input_3mf: Path,
    cli_exe: Path | None = None,
    allow_supports: bool = False,
    expected_wall_loops: int | None = None,
    expected_flow_ratio: float | None = None,
    out_gcode_3mf: Path | None = None,
    timeout_sec: int = 600,
    report_base_dir: Path | None = None,
) -> tuple[dict[str, Any], Path | None]:
    """Slice and verify a single `.3mf` file headlessly with Bambu Studio CLI.

    Returns `(result_dict, saved_gcode_3mf_path_or_None)`.
    """
    src = Path(input_3mf).resolve()
    if not src.is_file():
        raise FileNotFoundError(f".3mf file not found: {src}")

    if cli_exe is None:
        cli_exe = find_bambu_studio_cli()

    input_meta = inspect_input_3mf(src)
    exp_walls = expected_wall_loops if expected_wall_loops is not None else input_meta["wall_loops"]
    exp_flow_list = input_meta["filament_flow_ratio"]

    failures: list[str] = []
    warnings: list[str] = []
    plate_reports: list[dict[str, Any]] = []
    saved_path: Path | None = None

    def _run_in_dir(work_dir: Path) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
        export_name = f"{src.stem}.gcode.3mf"
        cmd = [
            str(cli_exe),
            "--slice",
            "0",
            "--outputdir",
            str(work_dir),
            "--export-3mf",
            export_name,
            str(src),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec, check=False)
        return proc, work_dir / "result.json", work_dir / export_name

    with tempfile.TemporaryDirectory(prefix="slice_verify_") as td:
        work_dir = Path(td)
        proc, result_json_path, gcode_3mf_path = _run_in_dir(work_dir)
        stdout_tail = (proc.stdout or "")[-2000:]
        stderr_tail = (proc.stderr or "")[-2000:]

        if proc.returncode != 0:
            failures.append(f"Bambu Studio CLI exited with code {proc.returncode}")

        for stream_name, stream_txt in (("stdout", stdout_tail), ("stderr", stderr_tail)):
            for line in stream_txt.splitlines():
                low = line.lower()
                if any(tok in low for tok in _BAD_WARNING_TOKENS):
                    warnings.append(f"[{stream_name}] {line.strip()}")

        result_data: dict[str, Any] = {}
        if result_json_path.is_file():
            result_data = json.loads(result_json_path.read_text(encoding="utf-8", errors="replace"))
            rc = result_data.get("return_code", -1)
            err_s = str(result_data.get("error_string", ""))
            if rc != 0:
                failures.append(f"result.json return_code={rc} (error_string={err_s!r})")
            if err_s and err_s.lower() not in ("success.", "success"):
                failures.append(f"result.json error_string={err_s!r}")
        else:
            failures.append("Missing result.json from Bambu Studio CLI")

        if not gcode_3mf_path.is_file():
            failures.append(f"Missing sliced output archive: {gcode_3mf_path.name}")
            return {
                "file": _portable_path(src, report_base_dir),
                "passed": False,
                "cli_exit_code": proc.returncode,
                "slicer_return_code": result_data.get("return_code"),
                "allow_supports": allow_supports,
                "warnings": warnings,
                "failures": failures,
                "plates": [],
            }, None

        if out_gcode_3mf is not None:
            dest = Path(out_gcode_3mf).resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(gcode_3mf_path, dest)
            saved_path = dest

        result_plates_by_id = {
            int(p.get("id", idx + 1)): p
            for idx, p in enumerate(result_data.get("sliced_plates", []) or [])
        }
        if not result_plates_by_id:
            failures.append("result.json reported zero sliced_plates")

        with zipfile.ZipFile(gcode_3mf_path, "r") as zf:
            znames = set(zf.namelist())
            si_plates: list[dict[str, Any]] = []
            if "Metadata/slice_info.config" in znames:
                si_plates = _parse_slice_info(zf.read("Metadata/slice_info.config"))
            else:
                failures.append("Missing Metadata/slice_info.config in sliced .gcode.3mf")

            # Build per-plate identify_id -> object_id lookup from input model_settings.config
            id_to_obj_global: dict[str, dict[str, Any]] = {}
            for _, inst_list in input_meta["plates"].items():
                for inst in inst_list:
                    oid = inst["object_id"]
                    if inst["identify_id"] and oid in input_meta["objects"]:
                        id_to_obj_global[inst["identify_id"]] = input_meta["objects"][oid]

            # Bambu Studio renumbers duplicate-instance identify_ids (keeping the first
            # instance ID), so also keep a name -> object metadata map for brim lookup.
            obj_by_name: dict[str, dict[str, Any]] = {
                o["name"]: o for o in input_meta["objects"].values() if o.get("name")
            }

            for sp in si_plates:
                pidx = sp["index"]
                p_failures: list[str] = []
                p_warnings: list[str] = []
                rp = result_plates_by_id.get(pidx, {})

                wm = str(rp.get("warning_message", "") or "").strip()
                if wm:
                    p_warnings.append(wm)
                    warnings.append(f"plate_{pidx}: {wm}")
                    if any(tok in wm.lower() for tok in _BAD_WARNING_TOKENS):
                        p_failures.append(f"Slicer warning: {wm}")
                    else:
                        p_failures.append(f"Non-empty plate warning_message: {wm}")

                if sp["outside"]:
                    p_failures.append("Plate contains out-of-bounds object(s) (outside=true)")

                # Check feature_type_times for support time
                ftt = rp.get("feature_type_times", {}) or {}
                sup_time = float(ftt.get("Support", 0.0) or 0.0) + float(
                    ftt.get("Support interface", 0.0) or 0.0
                )

                # Parse plate G-code
                gc_name = f"Metadata/plate_{pidx}.gcode"
                if gc_name not in znames:
                    p_failures.append(f"Missing {gc_name} inside sliced .gcode.3mf")
                    gc_stats = {
                        "layer_count": 0,
                        "config": {},
                        "total_extrusion_lines": 0,
                        "support_extrusion_lines": 0,
                        "feature_counts": {},
                        "layer1_brim_pts": [],
                        "layer1_wall_pts_by_obj": {},
                        "layer1_brim_count_by_obj": {},
                    }
                else:
                    gc_text = zf.read(gc_name).decode("utf-8", errors="replace")
                    gc_stats = _parse_gcode_config_and_stats(gc_text)

                if gc_stats["layer_count"] < 1:
                    p_failures.append("Plate produced 0 sliced layers")
                if gc_stats["total_extrusion_lines"] < 1:
                    p_failures.append("Plate produced 0 extrusion moves")

                # Support check
                sup_lines = int(gc_stats["support_extrusion_lines"])
                sup_weight = float(sp["support_weight_g"])
                sup_used = bool(sp["support_used"])
                sup_fil = any(f["used_for_support"] for f in sp["filaments"])
                sup_detected = sup_lines > 0 or sup_weight > 0.0 or sup_used or sup_fil or sup_time > 0.0
                if sup_detected and not allow_supports:
                    p_failures.append(
                        f"Unexpected support detected (support_used={sup_used}, "
                        f"support_weight_g={sup_weight}, support_extrusion_lines={sup_lines}, "
                        f"support_time_s={sup_time:.2f}, filament_used_for_support={sup_fil})"
                    )

                # Override survival checks
                gc_cfg = gc_stats["config"]
                sliced_walls = _parse_int(gc_cfg.get("wall_loops"))
                if sliced_walls is None:
                    sliced_walls = _parse_int(result_data.get("wall_loops"))
                walls_ok = True
                if exp_walls is not None and exp_walls > 0:
                    if sliced_walls != exp_walls:
                        walls_ok = False
                        p_failures.append(
                            f"wall_loops override did not survive: expected {exp_walls}, got {sliced_walls}"
                        )

                sliced_flows = _parse_float_list(gc_cfg.get("filament_flow_ratio"))
                flow_ok = True
                ftypes = input_meta["filament_types"]
                if expected_flow_ratio is not None:
                    for idx, val in enumerate(sliced_flows):
                        if idx < len(ftypes) and ftypes[idx] == "TPU":
                            continue
                        if abs(val - expected_flow_ratio) > 0.005:
                            flow_ok = False
                            p_failures.append(
                                f"filament_flow_ratio[{idx}] expected {expected_flow_ratio:.2f}, got {val:.3f}"
                            )
                elif exp_flow_list and sliced_flows:
                    for idx in range(min(len(exp_flow_list), len(sliced_flows))):
                        if idx < len(ftypes) and ftypes[idx] == "TPU":
                            continue
                        if abs(sliced_flows[idx] - exp_flow_list[idx]) > 0.005:
                            flow_ok = False
                            p_failures.append(
                                f"filament_flow_ratio[{idx}] override did not survive: "
                                f"expected {exp_flow_list[idx]:.2f}, got {sliced_flows[idx]:.3f}"
                            )

                # Per-object brim presence/absence verification on Layer 1
                brim_checks: list[dict[str, Any]] = []
                l1_brim_pts = gc_stats["layer1_brim_pts"]
                l1_walls_by_id = gc_stats["layer1_wall_pts_by_obj"]
                l1_brim_cnt = gc_stats["layer1_brim_count_by_obj"]
                global_brim = input_meta["brim_type"]

                for sobj in sp["objects"]:
                    if sobj["skipped"]:
                        continue
                    iid = sobj["identify_id"]
                    oname = sobj["name"]
                    meta = id_to_obj_global.get(iid) or obj_by_name.get(oname)
                    if meta is None:
                        continue
                    eff_brim = meta["brim_type"] or global_brim
                    expect_no_brim = eff_brim == "no_brim"
                    wall_pts = l1_walls_by_id.get(iid, [])
                    direct_brim_moves = l1_brim_cnt.get(iid, 0)
                    min_brim_dist = _min_point_distance(l1_brim_pts, wall_pts) if (l1_brim_pts and wall_pts) else float("inf")

                    b_ok = True
                    reason = ""
                    if expect_no_brim:
                        if direct_brim_moves > 0:
                            b_ok = False
                            reason = f"no_brim object has {direct_brim_moves} direct Brim moves"
                        elif math.isfinite(min_brim_dist) and min_brim_dist <= 0.35:
                            b_ok = False
                            reason = f"brim approaches no_brim object at {min_brim_dist:.3f} mm (<= 0.35 mm)"
                    else:
                        if wall_pts:
                            if not l1_brim_pts:
                                b_ok = False
                                reason = f"expected brim ({eff_brim}) but plate has zero Brim extrusions"
                            elif not (math.isfinite(min_brim_dist) and min_brim_dist <= 1.50):
                                b_ok = False
                                reason = (
                                    f"expected brim ({eff_brim}) near object, "
                                    f"nearest brim is {min_brim_dist:.3f} mm (> 1.50 mm)"
                                )
                    if not b_ok:
                        p_failures.append(f"Brim check failed for {oname} (id={iid}): {reason}")

                    brim_checks.append({
                        "identify_id": iid,
                        "name": oname,
                        "expected_brim_type": eff_brim,
                        "direct_brim_moves": direct_brim_moves,
                        "min_brim_dist_mm": round(min_brim_dist, 4) if math.isfinite(min_brim_dist) else None,
                        "passed": b_ok,
                        "note": reason or "OK",
                    })

                p_passed = not p_failures
                failures.extend(f"plate_{pidx}: {msg}" for msg in p_failures)

                plate_reports.append({
                    "plate_index": pidx,
                    "passed": p_passed,
                    "layer_count": gc_stats["layer_count"],
                    "weight_g": round(float(sp["weight_g"]), 2),
                    "prediction_sec": round(float(sp["prediction_sec"]), 1),
                    "prediction_min": round(float(sp["prediction_sec"]) / 60.0, 1),
                    "filaments": sp["filaments"],
                    "outside": sp["outside"],
                    "support_used": sup_used,
                    "support_weight_g": round(sup_weight, 3),
                    "support_extrusion_lines": sup_lines,
                    "support_time_sec": round(sup_time, 2),
                    "warnings": p_warnings,
                    "overrides": {
                        "expected_wall_loops": exp_walls,
                        "sliced_wall_loops": sliced_walls,
                        "wall_loops_ok": walls_ok,
                        "wall_generator": gc_cfg.get("wall_generator", ""),
                        "expected_flow_ratio": expected_flow_ratio if expected_flow_ratio is not None else exp_flow_list,
                        "sliced_flow_ratio": sliced_flows,
                        "flow_ratio_ok": flow_ok,
                        "sparse_infill_density": gc_cfg.get("sparse_infill_density", ""),
                        "global_brim_type": gc_cfg.get("brim_type", ""),
                        "global_brim_width": gc_cfg.get("brim_width", ""),
                    },
                    "brim_checks": brim_checks,
                    "failures": p_failures,
                })

    all_passed = not failures and bool(plate_reports)
    summary: dict[str, Any] = {
        "file": _portable_path(src, report_base_dir),
        "gcode_3mf": _portable_path(saved_path, report_base_dir) if saved_path else None,
        "passed": all_passed,
        "cli_exit_code": proc.returncode,
        "slicer_return_code": result_data.get("return_code"),
        "allow_supports": allow_supports,
        "plate_count": len(plate_reports),
        "total_weight_g": round(sum(p["weight_g"] for p in plate_reports), 2),
        "total_prediction_min": round(sum(p["prediction_min"] for p in plate_reports), 1),
        "warnings": warnings,
        "failures": failures,
        "plates": plate_reports,
    }
    return summary, saved_path


def verify_3mf_slicing(
    paths_3mf: list[Path | str],
    allow_supports: bool = False,
    expected_wall_loops: int | None = None,
    expected_flow_ratio: float | None = None,
    out_gcode_dir: Path | str | None = None,
    report_base_dir: Path | None = None,
) -> tuple[dict[str, Any], list[Path]]:
    """Verify one or more `.3mf` files via Bambu Studio CLI."""
    cli_exe = find_bambu_studio_cli()
    results: list[dict[str, Any]] = []
    saved_paths: list[Path] = []
    all_failures: list[str] = []

    gcode_dir = Path(out_gcode_dir).resolve() if out_gcode_dir else None
    if gcode_dir is not None:
        gcode_dir.mkdir(parents=True, exist_ok=True)

    for raw in paths_3mf:
        p = Path(raw).resolve()
        dest = (gcode_dir / f"{p.stem}.gcode.3mf") if gcode_dir is not None else None
        res, saved = verify_single_3mf(
            p,
            cli_exe=cli_exe,
            allow_supports=allow_supports,
            expected_wall_loops=expected_wall_loops,
            expected_flow_ratio=expected_flow_ratio,
            out_gcode_3mf=dest,
            report_base_dir=report_base_dir,
        )
        results.append(res)
        if saved is not None:
            saved_paths.append(saved)
        if not res["passed"]:
            all_failures.extend(f"{res['file']}: {f}" for f in res["failures"])

    gate_report = {
        "gate": "gate1_bambu_slicer",
        "slicer_binary": cli_exe.name,
        "passed": not all_failures and bool(results),
        "files_checked": len(results),
        "failures": all_failures,
        "files": results,
    }
    return gate_report, saved_paths


def _merge_into_report(merge_path: Path, key: str, payload: dict[str, Any]) -> None:
    if merge_path.is_file():
        report = json.loads(merge_path.read_text(encoding="utf-8"))
    else:
        report = {"passed": True}
    report[key] = payload
    if not payload.get("passed", False):
        report["passed"] = False
    merge_path.parent.mkdir(parents=True, exist_ok=True)
    merge_path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gate 1: Headless Bambu Studio CLI slicer verification for .3mf files."
    )
    parser.add_argument("--input", nargs="+", required=True, help="One or more input .3mf files.")
    parser.add_argument(
        "--allow-supports",
        action="store_true",
        help="Allow support extrusions (default: assert zero supports).",
    )
    parser.add_argument("--expected-wall-loops", type=int, help="Override expected wall_loops count.")
    parser.add_argument("--expected-flow-ratio", type=float, help="Override expected filament_flow_ratio.")
    parser.add_argument(
        "--out-gcode-dir",
        help="Optional directory to retain sliced .gcode.3mf archives for Gate 3 inspection.",
    )
    parser.add_argument("--output", help="Optional JSON output report path.")
    parser.add_argument(
        "--merge-report",
        help="Optional existing verification_report.json to merge `slicer_gate` results into.",
    )
    args = parser.parse_args(argv)

    base_dir = Path(args.output).resolve().parent if args.output else (
        Path(args.merge_report).resolve().parent if args.merge_report else Path.cwd()
    )

    try:
        gate_report, _ = verify_3mf_slicing(
            args.input,
            allow_supports=args.allow_supports,
            expected_wall_loops=args.expected_wall_loops,
            expected_flow_ratio=args.expected_flow_ratio,
            out_gcode_dir=args.out_gcode_dir,
            report_base_dir=base_dir,
        )
    except Exception as exc:
        print(f"ERROR (Gate 1): {exc}", file=sys.stderr)
        return 1

    if args.output:
        out_p = Path(args.output)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(gate_report, indent=2), encoding="utf-8")

    if args.merge_report:
        _merge_into_report(Path(args.merge_report), "slicer_gate", gate_report)

    status = "PASSED" if gate_report["passed"] else "FAILED"
    print(
        f"Gate 1 Slicer Verification {status}: "
        f"{gate_report['files_checked']} file(s), {len(gate_report['failures'])} failure(s)."
    )
    for f in gate_report["files"]:
        for p in f["plates"]:
            print(
                f"  - {f['file']} plate_{p['plate_index']}: "
                f"{'PASS' if p['passed'] else 'FAIL'} | {p['layer_count']} layers | "
                f"{p['weight_g']} g | {p['prediction_min']} min | "
                f"supports={p['support_extrusion_lines']} lines / {p['support_weight_g']} g | "
                f"walls={p['overrides']['sliced_wall_loops']}"
            )
    return 0 if gate_report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
