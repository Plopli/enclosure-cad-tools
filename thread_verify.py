#!/usr/bin/env python3
"""Gate 7: Automated Helical Thread Integrity, STL Parity, Mating Clearance & G-code Gate.

Supports two modes:
1. Declarative Spec Mode (`--spec verify_threads.json`):
   - B-Rep 80-point axial crest-and-trough `isInside()` probes at `r_mid = 0.5*(r_minor + r_major)`
     across multiple probe angles (verifies unbroken 360-deg turns & transition count).
   - Binary STL watertightness (`isSolid()`, `not hasNonManifolds()`, `bad_edges == 0`) and
     vertex radial-band span (`>= 0.70 * (r_major - r_minor)`).
   - Mating thread pair axial phase sweep (default 12 steps across 1 pitch) asserting
     `min_collision_mm3 <= 0.001` and logging zero-collision window & axial backlash.
   - Optional Bambu Studio sliced G-code `; FEATURE: Outer wall` modulation check (`--gcode-dir`).
   - Automatic STEP B-Rep cross-section audit sheet (`renders/threads/<stem>_thread_audit.png`).
2. Auto-Scan Mode (`--project-dir <dir>` when no `verify_threads.json` exists):
   - Scans top-level `*.py`, `*.FCStd`, and `step/*.step` for modeled 3D-printed helical threads
     and unsafe multi-turn `Part.makeHelix` + `makePipeShell(..., True, True)` sweeps.
   - Returns PASS (`threaded_parts_found = 0`) when no printable helical threads are present.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import struct
import sys
from pathlib import Path
from typing import Any

import FreeCAD
import Mesh
import Part

_LOCAL_DIR = str(Path(__file__).resolve().parent)
if _LOCAL_DIR not in sys.path:
    sys.path.insert(0, _LOCAL_DIR)

RE_X = re.compile(r"\bX([\-0-9.]+)")
RE_Y = re.compile(r"\bY([\-0-9.]+)")
RE_E = re.compile(r"\bE([\-0-9.]+)")

_IGNORED_OBJ_PREFIXES = (
    "KO_",
    "Hardware_",
    "Sub_",
    "Keepout_",
    "VESA_Gauge_M4_Screw",
    "Top_Heatsink_Screws",
    "Under_NVMe_M2_Screw",
)
_PRINTABLE_THREAD_PAT = re.compile(
    r"(thumbscrew|nut_spindle|tr\d+x\d+|leadscrew|threaded_|spindle_donor|spindle_takeup|cap_journal_.*brake)",
    re.IGNORECASE,
)
_UNSAFE_HELIX_RE = re.compile(r"makeHelix\s*\(", re.IGNORECASE)
_PIPESHELL_RE = re.compile(r"makePipeShell\s*\(", re.IGNORECASE)
_TRAP_THREAD_RE = re.compile(r"\bmake_trapezoidal_thread_solid\s*\(")


def _portable_path(raw_path: str | Path, base_dir: Path | None = None) -> str:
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


def _binary_stl_bad_edges(stl_path: Path) -> int:
    raw = stl_path.read_bytes()
    if len(raw) < 84:
        return -1
    ntri = struct.unpack("<I", raw[80:84])[0]
    if 84 + ntri * 50 != len(raw):
        return -1
    edges: dict[tuple[tuple[float, float, float], tuple[float, float, float]], int] = {}
    off = 84
    for _ in range(ntri):
        _, _, _, x1, y1, z1, x2, y2, z2, x3, y3, z3, _ = struct.unpack_from("<12fH", raw, off)
        off += 50
        vs = (
            (round(x1, 4), round(y1, 4), round(z1, 4)),
            (round(x2, 4), round(y2, 4), round(z2, 4)),
            (round(x3, 4), round(y3, 4), round(z3, 4)),
        )
        for a, b in ((vs[0], vs[1]), (vs[1], vs[2]), (vs[2], vs[0])):
            e = (a, b) if a < b else (b, a)
            edges[e] = edges.get(e, 0) + 1
    return sum(1 for c in edges.values() if c != 2)


def _apply_align_transform(shape: Part.Shape, tf: dict[str, Any] | None) -> Part.Shape:
    s = shape.copy()
    if not tf:
        return s
    # Supports ordered list of ops or shorthand dict {pre_translate, rotate_x_deg, rotate_y_deg, rotate_z_deg, translate}
    if "pre_translate" in tf:
        v = tf["pre_translate"]
        s.translate(FreeCAD.Vector(float(v[0]), float(v[1]), float(v[2])))
    if abs(float(tf.get("rotate_x_deg", 0.0))) > 1e-9:
        c = tf.get("rotate_center", [0.0, 0.0, 0.0])
        s.rotate(FreeCAD.Vector(*[float(x) for x in c]), FreeCAD.Vector(1.0, 0.0, 0.0), float(tf["rotate_x_deg"]))
    if abs(float(tf.get("rotate_y_deg", 0.0))) > 1e-9:
        c = tf.get("rotate_center", [0.0, 0.0, 0.0])
        s.rotate(FreeCAD.Vector(*[float(x) for x in c]), FreeCAD.Vector(0.0, 1.0, 0.0), float(tf["rotate_y_deg"]))
    if abs(float(tf.get("rotate_z_deg", 0.0))) > 1e-9:
        c = tf.get("rotate_center", [0.0, 0.0, 0.0])
        s.rotate(FreeCAD.Vector(*[float(x) for x in c]), FreeCAD.Vector(0.0, 0.0, 1.0), float(tf["rotate_z_deg"]))
    if "translate" in tf:
        v = tf["translate"]
        s.translate(FreeCAD.Vector(float(v[0]), float(v[1]), float(v[2])))
    return s


def _make_axis_point(axis: str, c1: float, c2: float, t: float, r: float, angle_deg: float) -> FreeCAD.Vector:
    ang = math.radians(angle_deg)
    ca, sa = math.cos(ang), math.sin(ang)
    if axis == "z":
        return FreeCAD.Vector(c1 + r * ca, c2 + r * sa, t)
    if axis == "y":
        return FreeCAD.Vector(c1 + r * ca, t, c2 + r * sa)
    return FreeCAD.Vector(t, c1 + r * ca, c2 + r * sa)


def _find_gcode_file(gcode_dir: Path, plate: int) -> Path | None:
    candidates = [
        gcode_dir / f"plate_{plate}.gcode",
        gcode_dir / f"p{plate}" / f"plate_{plate}.gcode",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def _check_gcode_thread(
    gcode_dir: Path,
    gc_spec: dict[str, Any],
    r_minor: float,
    r_major: float,
    kind: str,
) -> dict[str, Any]:
    plate = int(gc_spec["plate"])
    gp = _find_gcode_file(gcode_dir, plate)
    if gp is None:
        return {"passed": False, "plate": plate, "error": f"plate_{plate}.gcode not found in {gcode_dir.name}"}

    nominal_depth = r_major - r_minor
    min_span = float(gc_spec.get("min_span_mm", 0.65 * nominal_depth))
    cur_z = 0.0
    cur_x: float | None = None
    cur_y: float | None = None
    feat = ""

    if "horizontal_axis" in gc_spec:
        h_axis = str(gc_spec["horizontal_axis"]).lower()
        c_perp = float(gc_spec["c_perp"])
        t0, t1 = float(gc_spec["t_range"][0]), float(gc_spec["t_range"][1])
        target_z = float(gc_spec.get("target_z", 9.40))
        pts_pos: list[float] = []
        pts_neg: list[float] = []
        with gp.open("r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                if ln.startswith("; Z_HEIGHT:"):
                    cur_z = float(ln.split(":")[1].strip())
                    if cur_z > target_z + 0.15:
                        break
                    continue
                if ln.startswith("; FEATURE:"):
                    feat = ln
                    continue
                if abs(cur_z - target_z) > 0.05 or "Outer wall" not in feat:
                    continue
                if ln.startswith(("G1 ", "G2 ", "G3 ")):
                    mx, my, me = RE_X.search(ln), RE_Y.search(ln), RE_E.search(ln)
                    if mx:
                        cur_x = float(mx.group(1))
                    if my:
                        cur_y = float(my.group(1))
                    if me and float(me.group(1)) > 0 and cur_x is not None and cur_y is not None:
                        ax = cur_x if h_axis == "x" else cur_y
                        perp = (cur_y - c_perp) if h_axis == "x" else (cur_x - c_perp)
                        if t0 <= ax <= t1 and max(2.0, r_minor - 2.0) <= abs(perp) <= r_major + 1.8:
                            if perp > 0:
                                pts_pos.append(perp)
                            else:
                                pts_neg.append(-perp)
        if not pts_pos or not pts_neg:
            return {"passed": False, "plate": plate, "error": f"No outer-wall points @ Z={target_z:.2f}"}
        span_pos = max(pts_pos) - min(pts_pos)
        span_neg = max(pts_neg) - min(pts_neg)
        span = min(span_pos, span_neg)
        return {
            "passed": span >= min_span,
            "plate": plate,
            "mode": "horizontal_single_z",
            "target_z_mm": target_z,
            "span_pos_mm": round(span_pos, 3),
            "span_neg_mm": round(span_neg, 3),
            "span_mm": round(span, 3),
            "min_span_mm": round(min_span, 3),
            "range_pos_mm": [round(min(pts_pos), 2), round(max(pts_pos), 2)],
            "range_neg_mm": [round(min(pts_neg), 2), round(max(pts_neg), 2)],
        }

    # Vertical Z thread
    gx, gy = float(gc_spec["center"][0]), float(gc_spec["center"][1])
    z0, z1 = float(gc_spec["z_range"][0]), float(gc_spec["z_range"][1])
    r0, r1 = float(gc_spec["r_band"][0]), float(gc_spec["r_band"][1])
    layers: dict[float, list[float]] = {}
    with gp.open("r", encoding="utf-8", errors="ignore") as f:
        for ln in f:
            if ln.startswith("; Z_HEIGHT:"):
                cur_z = float(ln.split(":")[1].strip())
                if cur_z > z1 + 0.5:
                    break
                continue
            if ln.startswith("; FEATURE:"):
                feat = ln
                continue
            if not (z0 <= cur_z <= z1) or "Outer wall" not in feat:
                continue
            if ln.startswith(("G1 ", "G2 ", "G3 ")):
                mx, my, me = RE_X.search(ln), RE_Y.search(ln), RE_E.search(ln)
                if mx:
                    cur_x = float(mx.group(1))
                if my:
                    cur_y = float(my.group(1))
                if me and float(me.group(1)) > 0 and cur_x is not None and cur_y is not None:
                    dx, dy = cur_x - gx, cur_y - gy
                    r = math.hypot(dx, dy)
                    ang = abs(math.degrees(math.atan2(dy, dx)))
                    if r0 <= r <= r1 and ang <= 22.0:
                        layers.setdefault(round(cur_z, 2), []).append(r)
    if not layers:
        return {"passed": False, "plate": plate, "error": "No outer-wall points at theta~0 deg"}
    vals = [min(v) if kind == "internal" else max(v) for v in layers.values()]
    span = max(vals) - min(vals)
    return {
        "passed": span >= min_span,
        "plate": plate,
        "mode": "vertical_theta0",
        "layers_checked": len(layers),
        "r_range_mm": [round(min(vals), 2), round(max(vals), 2)],
        "span_mm": round(span, 3),
        "min_span_mm": round(min_span, 3),
    }


def _render_thread_audit_sheet(
    thread_entries: list[tuple[dict[str, Any], Part.Shape]],
    out_png: Path,
) -> None:
    if not thread_entries:
        return
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    n = len(thread_entries)
    cols = min(4, max(1, n))
    rows = int(math.ceil(n / cols))
    fig, axes = plt.subplots(rows, cols, figsize=(4.0 * cols, 3.6 * rows), dpi=130, facecolor="#11161d")
    axes_list = list(np.atleast_1d(axes).flat)

    for ax, (entry, shp) in zip(axes_list, thread_entries):
        axis = str(entry["axis"]).lower()
        c1, c2 = float(entry["center"][0]), float(entry["center"][1])
        t0, t1 = float(entry["t_range"][0]), float(entry["t_range"][1])
        r_min, r_maj = float(entry["r_minor"]), float(entry["r_major"])

        if axis == "z":
            wires = shp.slice(FreeCAD.Vector(0, 1, 0), c2)
            map_fn = lambda p, _c1=c1: (p.x - _c1, p.z)
            xlim = (r_min - 2.8, r_maj + 2.8) if r_maj > 20.0 else (-(r_maj + 3.0), r_maj + 3.0)
            ylim = (t0 - 2.5, t1 + 2.5)
            xlabel, ylabel = "R (mm)", "Z (mm)"
        elif axis == "y":
            wires = shp.slice(FreeCAD.Vector(1, 0, 0), c1)
            map_fn = lambda p: (p.y, p.z)
            xlim = (t0 - 3.0, t1 + 3.0)
            ylim = (max(-1.0, c2 - r_maj - 2.0), c2 + r_maj + 2.5)
            xlabel, ylabel = "Y (mm)", "Z (mm)"
        else:
            wires = shp.slice(FreeCAD.Vector(0, 1, 0), c2)
            map_fn = lambda p: (p.x, p.z)
            xlim = (t0 - 3.0, t1 + 3.0)
            ylim = (max(-1.0, c1 - r_maj - 2.0), c1 + r_maj + 2.5)
            xlabel, ylabel = "X (mm)", "Z (mm)"

        ax.set_facecolor("#18202a")
        for w in wires:
            for e in w.Edges:
                pts = e.discretize(Deflection=0.05)
                xy = np.array([map_fn(p) for p in pts])
                ax.plot(xy[:, 0], xy[:, 1], color="#38bdf8", linewidth=1.2)
        ax.set_title(
            f"{entry['name']}\n({entry['kind']}, P={entry['pitch']} mm)",
            color="#f1f5f9", fontsize=9, fontweight="bold", pad=5,
        )
        ax.set_xlim(*xlim)
        ax.set_ylim(*ylim)
        ax.set_aspect("equal", adjustable="box")
        ax.grid(True, color="#2d3a4b", linewidth=0.45, alpha=0.7)
        ax.tick_params(colors="#cbd5e1", labelsize=7)
        for sp in ax.spines.values():
            sp.set_color("#475569")
        ax.set_xlabel(xlabel, color="#94a3b8", fontsize=7)
        ax.set_ylabel(ylabel, color="#94a3b8", fontsize=7)

    for ax in axes_list[n:]:
        ax.axis("off")

    fig.suptitle(
        "Gate 7 Helical Thread Integrity — STEP B-Rep Cross-Section Audit",
        color="#e2e8f0", fontsize=12, fontweight="bold", y=0.985,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.955])
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, facecolor=fig.get_facecolor())
    plt.close(fig)


def _auto_scan_project(proj_dir: Path, base_dir: Path) -> dict[str, Any]:
    """Scan a project directory for unverified printable helical threads or unsafe sweeps."""
    skip_dirs = {"scripts", "archive", ".git", "__pycache__", "renders", "results", "build"}
    py_files = [
        p for p in sorted(proj_dir.glob("*.py"))
        if p.is_file()
    ]
    step_dir = proj_dir / "step"
    step_files = sorted(step_dir.glob("*.step")) if step_dir.is_dir() else []
    fcstd_files = sorted(proj_dir.glob("*.FCStd"))

    unsafe_helix_hits: list[str] = []
    unverified_thread_calls: list[str] = []
    suspected_parts: list[str] = []
    failures: list[str] = []

    for py in py_files:
        txt = py.read_text(encoding="utf-8", errors="ignore")
        if _UNSAFE_HELIX_RE.search(txt) and _PIPESHELL_RE.search(txt):
            msg = f"{py.name}: uses multi-turn makeHelix() + makePipeShell() (silent OCC boolean drop risk)"
            unsafe_helix_hits.append(msg)
            failures.append(msg)
        if _TRAP_THREAD_RE.search(txt):
            msg = f"{py.name}: calls make_trapezoidal_thread_solid() but no verify_threads.json exists"
            unverified_thread_calls.append(msg)
            failures.append(msg)

    for sf in step_files:
        stem = sf.stem
        if any(stem.startswith(pref) for pref in _IGNORED_OBJ_PREFIXES):
            continue
        if _PRINTABLE_THREAD_PAT.search(stem):
            suspected_parts.append(f"step/{sf.name}")

    for fc in fcstd_files:
        doc = None
        try:
            doc = FreeCAD.openDocument(str(fc))
            for obj in doc.Objects:
                nm = obj.Name
                if any(nm.startswith(pref) for pref in _IGNORED_OBJ_PREFIXES):
                    continue
                if _PRINTABLE_THREAD_PAT.search(nm):
                    suspected_parts.append(f"{fc.name}:{nm}")
        except Exception as exc:
            failures.append(f"{fc.name}: failed to open for thread scan ({exc})")
        finally:
            if doc is not None:
                FreeCAD.closeDocument(doc.Name)

    if suspected_parts:
        failures.append(
            f"Found suspected printable threaded part(s) without verify_threads.json: {suspected_parts}"
        )

    return {
        "gate": "gate7_thread_integrity",
        "mode": "auto_scan",
        "project_dir": _portable_path(proj_dir, base_dir),
        "py_files_scanned": len(py_files),
        "step_files_scanned": len(step_files),
        "fcstd_files_scanned": len(fcstd_files),
        "threaded_parts_found": len(suspected_parts),
        "suspected_parts": suspected_parts,
        "unsafe_helix_hits": unsafe_helix_hits,
        "unverified_thread_calls": unverified_thread_calls,
        "passed": not failures,
        "failures": failures,
    }


def run_thread_gate(
    spec_path: str | Path | None = None,
    project_dir: str | Path | None = None,
    fcstd_override: str | Path | None = None,
    stl_dir_override: str | Path | None = None,
    step_dir_override: str | Path | None = None,
    gcode_dir_override: str | Path | None = None,
    renders_dir: str | Path | None = None,
    report_base_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Execute Gate 7 in declarative spec mode or auto-scan mode."""
    if spec_path is None and project_dir is not None:
        pdir = Path(project_dir).resolve()
        candidate = pdir / "verify_threads.json"
        if candidate.is_file():
            spec_path = candidate
        else:
            bdir = Path(report_base_dir).resolve() if report_base_dir else pdir
            return _auto_scan_project(pdir, bdir)

    if spec_path is None:
        raise ValueError("Provide either spec_path or project_dir")

    spec_p = Path(spec_path).resolve()
    proj_dir = Path(project_dir).resolve() if project_dir else spec_p.parent
    base_dir = Path(report_base_dir).resolve() if report_base_dir else proj_dir
    spec = json.loads(spec_p.read_text(encoding="utf-8"))

    step_dir = Path(step_dir_override).resolve() if step_dir_override else (proj_dir / spec.get("step_dir", "step"))
    stl_dir = Path(stl_dir_override).resolve() if stl_dir_override else (proj_dir / spec.get("stl_dir", "stl"))
    gcode_dir = Path(gcode_dir_override).resolve() if gcode_dir_override else None
    out_renders = Path(renders_dir).resolve() if renders_dir else (proj_dir / spec.get("renders_dir", "renders/threads"))

    fcstd_path = None
    if fcstd_override:
        fcstd_path = Path(fcstd_override).resolve()
    elif spec.get("fcstd"):
        fcstd_path = (proj_dir / spec["fcstd"]).resolve()

    doc = None
    loaded_shapes: dict[str, Part.Shape] = {}
    part_results: list[dict[str, Any]] = []
    mating_results: list[dict[str, Any]] = []
    render_entries: list[tuple[dict[str, Any], Part.Shape]] = []
    failures: list[str] = []

    try:
        entries = list(spec.get("threads", []))
        if not entries:
            return {
                "gate": "gate7_thread_integrity",
                "mode": "spec",
                "spec": _portable_path(spec_p, base_dir),
                "passed": True,
                "threads": [],
                "mating_pairs": [],
                "failures": [],
            }

        for entry in entries:
            name = entry["name"]
            kind = str(entry["kind"]).lower()
            axis = str(entry["axis"]).lower()
            c1, c2 = float(entry["center"][0]), float(entry["center"][1])
            t0, t1 = float(entry["t_range"][0]), float(entry["t_range"][1])
            r_min, r_maj = float(entry["r_minor"]), float(entry["r_major"])
            pitch = float(entry["pitch"])
            r_mid = 0.5 * (r_min + r_maj)
            n_samples = int(entry.get("samples", 80))
            min_in = int(entry.get("min_in", 15))
            min_out = int(entry.get("min_out", 15))
            if "probe_angles_deg" in entry:
                angles = [float(a) for a in entry["probe_angles_deg"]]
            elif axis == "z":
                angles = [0.0, 90.0, 180.0, 270.0]
            else:
                angles = [0.0, 180.0]

            # Load B-Rep solid
            if entry.get("step_file"):
                step_p = step_dir / entry["step_file"]
                shp = Part.Shape()
                shp.read(str(step_p))
            elif entry.get("fcstd_object"):
                if doc is None:
                    if fcstd_path is None or not fcstd_path.is_file():
                        raise FileNotFoundError(f"Thread {name} needs fcstd_object but FCStd not found")
                    doc = FreeCAD.openDocument(str(fcstd_path))
                obj = doc.getObject(entry["fcstd_object"])
                if obj is None or obj.Shape.isNull():
                    raise ValueError(f"Missing FCStd object: {entry['fcstd_object']}")
                shp = obj.Shape
            else:
                raise ValueError(f"Thread {name} must define step_file or fcstd_object")

            loaded_shapes[name] = shp
            render_entries.append((entry, shp))

            p_fails: list[str] = []
            valid = bool(shp.isValid())
            n_solids = len(shp.Solids)
            vol = float(shp.Volume)
            if not valid or n_solids != 1 or vol <= 0.0:
                p_fails.append(f"invalid B-Rep (valid={valid}, solids={n_solids}, vol={vol:.2f})")

            # Multi-angle axial crest/trough probes
            min_trans_req = max(2, int(0.60 * (t1 - t0) / pitch) * 2)
            angle_reports: list[dict[str, Any]] = []
            for ang in angles:
                states: list[bool] = []
                for i in range(n_samples):
                    tv = t0 + (t1 - t0) * i / max(1, n_samples - 1)
                    pt = _make_axis_point(axis, c1, c2, tv, r_mid, ang)
                    states.append(bool(shp.isInside(pt, 0.01, True)))
                n_in = sum(1 for st in states if st)
                n_out = len(states) - n_in
                trans = sum(1 for a, b in zip(states, states[1:]) if a != b)
                a_ok = (n_in >= min_in and n_out >= min_out and trans >= min_trans_req)
                if not a_ok:
                    p_fails.append(
                        f"angle={ang:g} deg probe failed (in={n_in}, out={n_out}, trans={trans} < {min_trans_req})"
                    )
                angle_reports.append({
                    "angle_deg": ang,
                    "inside": n_in,
                    "outside": n_out,
                    "transitions": trans,
                    "passed": a_ok,
                })

            # Binary STL watertightness & radial band span check
            stl_report: dict[str, Any] | None = None
            stl_name = entry.get("stl_file") or (
                Path(entry["step_file"]).with_suffix(".stl").name if entry.get("step_file") else None
            )
            if stl_name and (stl_dir / stl_name).is_file():
                stl_p = stl_dir / stl_name
                m = Mesh.Mesh(str(stl_p))
                bad_edges = _binary_stl_bad_edges(stl_p)
                rs: list[float] = []
                r_lo_band = r_min - 0.50
                r_hi_band = r_maj + 0.50
                for pt in m.Points:
                    if axis == "z":
                        tv = pt.z
                        rr = math.hypot(pt.x - c1, pt.y - c2)
                    elif axis == "y":
                        tv = pt.y
                        rr = math.hypot(pt.x - c1, pt.z - c2)
                    else:
                        tv = pt.x
                        rr = math.hypot(pt.y - c1, pt.z - c2)
                    if t0 <= tv <= t1 and r_lo_band <= rr <= r_hi_band:
                        rs.append(rr)
                r_span = (max(rs) - min(rs)) if rs else 0.0
                req_span = 0.70 * (r_maj - r_min)
                stl_ok = bool(m.isSolid()) and not bool(m.hasNonManifolds()) and bad_edges == 0 and r_span >= req_span
                if not stl_ok:
                    p_fails.append(
                        f"STL check failed (solid={m.isSolid()}, bad_edges={bad_edges}, r_span={r_span:.2f} < {req_span:.2f})"
                    )
                stl_report = {
                    "file": stl_name,
                    "is_solid": bool(m.isSolid()),
                    "has_non_manifolds": bool(m.hasNonManifolds()),
                    "bad_edges": bad_edges,
                    "radial_span_mm": round(r_span, 3),
                    "min_radial_span_mm": round(req_span, 3),
                    "passed": stl_ok,
                }

            # Optional sliced G-code thread modulation check
            gcode_report: dict[str, Any] | None = None
            if gcode_dir is not None and entry.get("gcode"):
                gcode_report = _check_gcode_thread(gcode_dir, entry["gcode"], r_min, r_maj, kind)
                if not gcode_report["passed"]:
                    p_fails.append(f"G-code check failed: {gcode_report}")

            passed_part = not p_fails
            failures.extend(f"{name}: {msg}" for msg in p_fails)
            part_results.append({
                "name": name,
                "kind": kind,
                "axis": axis,
                "pitch_mm": pitch,
                "r_minor_mm": r_min,
                "r_major_mm": r_maj,
                "r_mid_mm": round(r_mid, 3),
                "volume_cm3": round(vol / 1000.0, 2),
                "angles": angle_reports,
                "stl": stl_report,
                "gcode": gcode_report,
                "passed": passed_part,
                "failures": p_fails,
            })

        # Mating thread pair phase-sweep collision check
        entry_map = {e["name"]: e for e in entries}
        for pair in spec.get("mating_pairs", []):
            pname = pair["name"]
            ext_name = pair["external"]
            int_name = pair["internal"]
            pitch = float(pair["pitch"])
            steps = int(pair.get("axial_steps", 12))
            col_tol = float(pair.get("collision_tol_mm3", 0.001))

            ext_raw = loaded_shapes[ext_name]
            int_raw = loaded_shapes[int_name]
            ext_aligned = _apply_align_transform(ext_raw, pair.get("external_transform"))
            int_aligned = _apply_align_transform(int_raw, pair.get("internal_transform"))

            # Clip both shapes to overlap cylinder for fast, clean exact B-Rep common()
            int_e = entry_map[int_name]
            clip_r = float(pair.get("clip_radius", float(int_e["r_major"]) + 3.0))
            cz0, cz1 = float(pair["clip_z_range"][0]), float(pair["clip_z_range"][1])
            cx, cy = float(pair.get("axis_xy", [0.0, 0.0])[0]), float(pair.get("axis_xy", [0.0, 0.0])[1])
            clip_cyl = Part.makeCylinder(clip_r, cz1 - cz0, FreeCAD.Vector(cx, cy, cz0), FreeCAD.Vector(0, 0, 1))
            int_clip = int_aligned.common(clip_cyl)

            ext_clip_env = Part.makeCylinder(
                clip_r, (cz1 - cz0) + pitch + 1.0, FreeCAD.Vector(cx, cy, cz0 - pitch - 0.5), FreeCAD.Vector(0, 0, 1)
            )
            ext_clip = ext_aligned.common(ext_clip_env)

            step_vols: list[dict[str, float]] = []
            for k in range(steps):
                dz = k * (pitch / steps)
                e_s = ext_clip.copy()
                e_s.translate(FreeCAD.Vector(0.0, 0.0, dz))
                v_col = float(e_s.common(int_clip).Volume)
                step_vols.append({"dz_mm": round(dz, 3), "collision_mm3": round(v_col, 5)})

            min_col = min(s["collision_mm3"] for s in step_vols)
            zero_steps = sum(1 for s in step_vols if s["collision_mm3"] <= col_tol)
            est_backlash = round(zero_steps * (pitch / steps), 3)
            p_ok = min_col <= col_tol and zero_steps >= 1
            if not p_ok:
                failures.append(f"mating_pair {pname}: min_collision={min_col:.4f} mm^3 (zero_steps={zero_steps})")
            mating_results.append({
                "name": pname,
                "external": ext_name,
                "internal": int_name,
                "pitch_mm": pitch,
                "axial_steps": steps,
                "min_collision_mm3": min_col,
                "zero_collision_steps": zero_steps,
                "est_axial_backlash_mm": est_backlash,
                "passed": p_ok,
                "steps": step_vols,
            })

        # Render STEP cross-section visual audit sheet
        audit_png_rel: str | None = None
        if render_entries and bool(spec.get("render_audit_png", True)):
            stem = re.sub(r"[^A-Za-z0-9_]+", "_", proj_dir.name).strip("_").lower()
            out_png = out_renders / f"{stem}_thread_audit.png"
            _render_thread_audit_sheet(render_entries, out_png)
            audit_png_rel = _portable_path(out_png, base_dir)
    finally:
        if doc is not None:
            FreeCAD.closeDocument(doc.Name)

    return {
        "gate": "gate7_thread_integrity",
        "mode": "spec",
        "spec": _portable_path(spec_p, base_dir),
        "threads_verified": sum(1 for r in part_results if r["passed"]),
        "threads_total": len(part_results),
        "mating_pairs_verified": sum(1 for r in mating_results if r["passed"]),
        "mating_pairs_total": len(mating_results),
        "gcode_checked": gcode_dir is not None,
        "audit_png": audit_png_rel,
        "passed": not failures,
        "failures": failures,
        "threads": part_results,
        "mating_pairs": mating_results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gate 7: Automated helical thread integrity, STL parity, mating & G-code verifier."
    )
    parser.add_argument("--spec", help="Path to verify_threads.json.")
    parser.add_argument("--project-dir", help="Project directory (auto-discovers verify_threads.json or runs auto-scan).")
    parser.add_argument("--fcstd", help="Optional .FCStd override.")
    parser.add_argument("--stl-dir", help="Optional stl/ directory override.")
    parser.add_argument("--step-dir", help="Optional step/ directory override.")
    parser.add_argument("--gcode-dir", help="Optional directory containing sliced plate_*.gcode files.")
    parser.add_argument("--renders-dir", help="Optional override for renders/threads/.")
    parser.add_argument("--output", help="Optional JSON output report path.")
    parser.add_argument("--merge-report", help="Optional verification_report.json to merge thread_gate into.")
    args = parser.parse_args(argv)

    if not args.spec and not args.project_dir:
        parser.error("Either --spec or --project-dir is required.")

    base_dir = (
        Path(args.output).resolve().parent
        if args.output
        else (
            Path(args.merge_report).resolve().parent
            if args.merge_report
            else (Path(args.project_dir).resolve() if args.project_dir else Path(args.spec).resolve().parent)
        )
    )

    try:
        report = run_thread_gate(
            spec_path=args.spec,
            project_dir=args.project_dir,
            fcstd_override=args.fcstd,
            stl_dir_override=args.stl_dir,
            step_dir_override=args.step_dir,
            gcode_dir_override=args.gcode_dir,
            renders_dir=args.renders_dir,
            report_base_dir=base_dir,
        )
    except Exception as exc:
        print(f"ERROR (Gate 7): {exc}", file=sys.stderr)
        return 1

    if args.output:
        out_p = Path(args.output)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if args.merge_report:
        mp = Path(args.merge_report)
        merged = json.loads(mp.read_text(encoding="utf-8")) if mp.is_file() else {"passed": True}
        merged["thread_gate"] = report
        if "passed" in merged:
            from slice_verify import _recompute_overall_passed
            merged["passed"] = _recompute_overall_passed(merged)
        if "all_passed" in merged:
            merged["all_passed"] = bool(merged["all_passed"]) and bool(report["passed"])
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(json.dumps(merged, indent=2), encoding="utf-8")

    status = "PASSED" if report["passed"] else "FAILED"
    if report["mode"] == "auto_scan":
        print(
            f"Gate 7 Thread Scan {status}: py={report['py_files_scanned']}, "
            f"step={report['step_files_scanned']}, fcstd={report['fcstd_files_scanned']}, "
            f"threaded_found={report['threaded_parts_found']}"
        )
    else:
        print(
            f"Gate 7 Thread Verification {status}: "
            f"{report['threads_verified']}/{report['threads_total']} threads, "
            f"{report['mating_pairs_verified']}/{report['mating_pairs_total']} mating pairs, "
            f"gcode={report['gcode_checked']}"
        )
        for tr in report["threads"]:
            stl_s = f"stl_span={tr['stl']['radial_span_mm']:.2f}" if tr.get("stl") else "stl=skip"
            gc_s = f"gc_span={tr['gcode']['span_mm']:.2f}" if tr.get("gcode") and "span_mm" in tr["gcode"] else "gc=skip"
            print(f"  - {tr['name']:<28} {'PASS' if tr['passed'] else 'FAIL'} | {stl_s} | {gc_s}")
        for mr in report["mating_pairs"]:
            print(
                f"  - {mr['name']:<28} {'PASS' if mr['passed'] else 'FAIL'} | "
                f"min_col={mr['min_collision_mm3']:.4f} mm^3 | zero_steps={mr['zero_collision_steps']}/{mr['axial_steps']} "
                f"(~{mr['est_axial_backlash_mm']:.2f} mm backlash)"
            )
    if report.get("failures"):
        for f in report["failures"]:
            print(f"  [FAIL] {f}", file=sys.stderr)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
