# Enclosure CAD Tools

Shared FreeCAD 1.0+ parametric primitives, headless script runner, geometry/collision verifier, and multi-angle 3D renderer used across the **Plopli** 3D-printable SBC and router enclosure repositories.

## Contents

| Script | Purpose |
| :--- | :--- |
| `freecad_runner.py` | Cross-platform headless FreeCAD Python locator (`Windows` / `macOS` / `Linux`, `FREECAD_PYTHON` override) and script dispatcher |
| `enclosure_primitives.py` | Parametric FreeCAD `Part` builders (rounded shells, unified Rev 4 **D1** Bayonet Cam lock helpers `make_dovetail_bayonet_socket`/`apply_dovetail_bayonet_socket`/`make_dovetail_key_bayonet`/`make_dovetail_bayonet_pin`/`dock_dovetail_bayonet_pin`, **Modular Split Coupler & Vertical Stacking** builders `cluster_pitch_split`/`make_coupler_key_male`/`make_coupler_key_female`/`orient_coupler_key_female_print`/`make_vertical_spine_rail`/`orient_vertical_spine_rail_flat`/`make_spine_inter_tier_spacer`/`make_tower_key`/`make_inter_tier_corner_riser`, **Hardened S2** 3-jaw collet helpers `make_collet_female_pedestal`/`make_collet_socket_cutter`/`make_collet_stacking_standoff`/`make_collet_locking_plug`/`dock_collet_locking_plug`, bulletproof half-turn ruled-loft `make_trapezoidal_thread_solid`, unified `pla_hw`/`engineering_polymer`/`rev4_universal` profiles, legacy opt-in compatibility helpers, SMA D-holes, button plungers, TPU/rigid feet) and paired `export_printable_part` / `export_step` / `export_assembly_step` exporters |
| `export_bambu_3mf.py` | Rev 4 Production-Locked Bambu Studio X1C `.3mf` slicer profiles: **PLA on Engineering Plate (`55 °C`, `0%` Aux fan, `X >= 80 mm` anti-left-edge packing, automatic native `brim_ears` via `Metadata/brim_ear_points.txt` with 1-based sequential object IDs + `brim_ears_max_angle=125`, `brim_ears_detection_length=1`)** and **ABS/ASA (`262 °C` ASA / `250 °C` ABS, `100 °C` bed, `0%` Aux, `10%` part fan, `14 mm³/s`, `0.94–0.95` flow ratio)**; preserves `no_brim` on flat D1 keys/cam pins/scraper blades and `outer_only` (`8 mm` @ `0.10 mm` gap) on vertical S2 standoffs/plugs; **Gate 2** X1C front-left cutter (`X: 0..18, Y: 0..28`) & front calibration keepout (`Y >= 15.0 mm`) with `patch_disable_x1c_front_calibration` auto-bypass + `NOTICE` for oversized single parts + `plate_world_origin` (2×2 grid for 3–4 plates, 5-col grid for 5+, `307.2 mm` stride) + `validate_bambu_name` |
| `verify_enclosure.py` | Automated manifold, boolean collision (`0.000 mm³`), port/vent corridor penetration, bed-adhesion flatness, minimum clearance, floor/post integrity, `--d1-spec-json`, `--s2-spec-json`, `--split-coupler-spec-json`, `--stl-dir` / `--step-dir` parity checker, **Gate 3** ray-cast / swept-corridor accessibility & blind-pocket checker (`--accessibility-spec`, `--auto-accessibility`), plus unified CLI hooks for **Gates 1, 2, 4, 5, 6, and 7** (`--slice-3mf`, `--require-pla-eng-plate`, `--slice-visual-dir`, `--fem-spec`, `--motion-spec`, `--thread-spec`, `--auto-threads`) |
| `slice_verify.py` | **Gate 1 & Gate 2:** Headless Bambu Studio CLI slicer verifier (`BAMBU_STUDIO_CLI` or standard install path discovery). **Gate 1** asserts exit code `0`, zero floating/empty/out-of-bounds/collision errors, zero support extrusions (unless `--allow-supports`), and override survival (`wall_loops`, `filament_flow_ratio`, per-object `brim_ears`/`outer_only`/`no_brim`, Aux fan `0%` via post-`; CHANGE_LAYER` `M106 P2`, Engineering Plate `55 °C` `M140`/`M190 S55` with `--require-pla-eng-plate`). **Gate 2** asserts zero X1C cutter-keepout hits and `>= 2.0 mm` clearance from Layer-1 `; FEATURE: Custom` extrusions (or recognizes `X1C_FRONT_CALIBRATION_BYPASSED` with `0` custom bed segments + prominent `NOTICE`) |
| `slice_visual_inspect.py` | **Gate 4:** Parses sliced `.gcode.3mf` layers (`G0`/`G1` + `G2`/`G3` arcs + `; FEATURE: Custom` bed extrusions), renders color-coded inspection PNGs into `renders/slices/` (Layer 1 bed + brims/mouse ears + cutter keepout + X1C cal/purge strip, auto-selected critical Z layers, mid-height perimeter & vertical X-Z audit strip), and runs automated floating-island, calibration-overlap (`< 2.0 mm`), overhang-chain, wall-loop, and brim-touch heuristics |
| `fem_verify.py` | **Gate 5:** Reusable headless FreeCAD 1.1 FEM runner (`Gmsh` 2nd-order `C3D10` tets + `C3D4` fallback + `CalculiX`) driven by `verify_fem.json`; enforces `>= 2×` load factor with built-in FDM anisotropy library (`PLA`, `PETG`, `ABS`, `ASA`), checking von Mises, directional **print-Z inter-layer tensile stress**, max shear, and elastic deflection; writes `results/fem_summary.md` and `renders/fem/*.png` |
| `motion_verify.py` | **Gate 6:** Full-cycle coupled kinematic B-Rep interference verifier driven by `verify_motion.json`; steps rotating/translating DOFs through full cycles asserting `0.0000 mm³` collision, logs minimum dynamic clearances and worst-case steps, and renders `renders/motion/*_keyframes.png` + `*_clearance_plot.png` |
| `thread_verify.py` | **Gate 7:** Automated helical thread integrity, binary STL radial-band parity, 12-phase mating zero-collision sweep, optional Bambu Studio G-code outer-wall modulation check, and STEP cross-section PNG audit (`verify_threads.json`), plus `--project-dir` auto-scan for non-threaded designs |
| `render_views.py` | Multi-angle Lambertian-shaded 3D PNG renderer (`exploded`, `single`, `front`, `side`, `rear`, `top`, `cluster`) |

## Prerequisites

- **FreeCAD 1.0+** (verified on FreeCAD 1.1)
- **Python 3.10+** (standard library only for `freecad_runner.py`; `matplotlib` and `numpy` bundled inside FreeCAD's Python for `render_views.py`)

## Standalone Usage

```bash
# Locate FreeCAD's Python interpreter
python freecad_runner.py locate

# Run any enclosure generator, verifier, or renderer
python freecad_runner.py run --script /path/to/build_enclosure.py
python freecad_runner.py run --script verify_enclosure.py -- check --fcstd Enclosure.FCStd \
  --accessibility-spec verify_accessibility.json \
  --slice-3mf Enclosure_Plate_PLA_Test.3mf \
  --require-pla-eng-plate \
  --slice-visual-dir renders/slices \
  --output verification_report.json
python freecad_runner.py run --script render_views.py -- render --fcstd Enclosure.FCStd --out-dir renders

# Standalone verification gates (Gates 1, 2, 4, 5, 6)
python slice_verify.py --input Enclosure_Plate_PLA_Test.3mf --require-pla-eng-plate --out-gcode-dir build/gcode --merge-report verification_report.json
python freecad_runner.py run --script slice_visual_inspect.py -- --input build/gcode/Enclosure_Plate_PLA_Test.gcode.3mf --out-dir renders/slices --merge-report verification_report.json
python freecad_runner.py run --script fem_verify.py -- --spec verify_fem.json --merge-report verification_report.json
python freecad_runner.py run --script motion_verify.py -- --spec verify_motion.json --merge-report verification_report.json
python freecad_runner.py run --script thread_verify.py -- --spec verify_threads.json --gcode-dir build/gcode --merge-report verification_report.json
```

Set `FREECAD_PYTHON=/path/to/freecad-python` if FreeCAD is installed in a non-standard location. Set `BAMBU_STUDIO_CLI=/path/to/bambu-studio` if Bambu Studio is installed outside default paths. Set `GMSH_BIN` / `CCX_BIN` to override bundled FreeCAD `gmsh` / `ccx` solvers.

## Using Inside Enclosure Repositories (`git subtree`)

Each enclosure repository vendors this toolkit under `scripts/` via `git subtree` so users can clone or download any enclosure repo and regenerate models offline without extra submodules or external paths:

```bash
# Initial add (from an enclosure repo root)
git subtree add --prefix=scripts https://github.com/Plopli/enclosure-cad-tools.git main --squash

# Pull updates later
git subtree pull --prefix=scripts https://github.com/Plopli/enclosure-cad-tools.git main --squash
```

## Used By (Enclosure Repositories)

- [Plopli/rpi5-p33-monitor-mount-enclosure](https://github.com/Plopli/rpi5-p33-monitor-mount-enclosure) — Raspberry Pi 5 + 52Pi P33 (EP-0241) Monitor-Mount Enclosure (BenQ PD2720U VESA 100×100 twin-rail cradle)
- [Plopli/rpi5-p33-wittypi5-enclosure](https://github.com/Plopli/rpi5-p33-wittypi5-enclosure) — Raspberry Pi 5 + 52Pi P33 + UUGear Witty Pi 5 3-tier enclosure
- [Plopli/bpi-r4-enclosure](https://github.com/Plopli/bpi-r4-enclosure) — Banana Pi BPI-R4 (Main V1.1) 2-tier enclosure
- [Plopli/enclosure-test-prints](https://github.com/Plopli/enclosure-test-prints) — Support-free FDM pin/socket, rabbet, dovetail, feet, and VESA fit-test calibration library

## AI-Assisted Creation

The artifacts in this repository (parametric CAD scripts, 3D models, STL/STEP exports, verification scripts, renders, and documentation) were created using AI — specifically **Antigravity** with **Gemini** — under human direction and review.

## License & Support

Copyright © 2026 **Plopli**

This CAD toolkit (FreeCAD runner, primitives, verification, and rendering scripts) is licensed under the **[Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International (CC BY-NC-SA 4.0)](LICENSE)** license:

- **Free for personal use & non-commercial remixes:** You may download, modify, and share derivatives for non-commercial purposes, provided you give appropriate credit to **Plopli** and distribute any derivatives under the same **CC BY-NC-SA 4.0** license.
- **Commercial licensing:** Commercial reproduction, sales of prints/kits/files, or commercial adaptations are **not** permitted under this license. Companies or individuals interested in a paid commercial license (with attribution) are welcome to contact [@Plopli](https://github.com/Plopli) on GitHub.
- **Support the project:** This toolkit is shared free of charge. If you use it and find it useful, you can support future enclosure designs, CAD tools, and test prints via [GitHub Sponsors](https://github.com/sponsors/Plopli) or [Ko-fi](https://ko-fi.com/plopli).
