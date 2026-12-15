# Enclosure CAD Tools

Shared FreeCAD 1.0+ parametric primitives, headless script runner, geometry/collision verifier, and multi-angle 3D renderer used across the **Plopli** 3D-printable SBC and router enclosure repositories.

## Contents

| Script | Purpose |
| :--- | :--- |
| `freecad_runner.py` | Cross-platform headless FreeCAD Python locator (`Windows` / `macOS` / `Linux`, `FREECAD_PYTHON` override) and script dispatcher |
| `enclosure_primitives.py` | Parametric FreeCAD `Part` builders (rounded shells, unified Rev 4 **D1** Bayonet Cam lock helpers `make_dovetail_bayonet_socket`/`apply_dovetail_bayonet_socket`/`make_dovetail_key_bayonet`/`make_dovetail_bayonet_pin`/`dock_dovetail_bayonet_pin`, **Hardened S2** 3-jaw collet helpers `make_collet_female_pedestal`/`make_collet_socket_cutter`/`make_collet_stacking_standoff`/`make_collet_locking_plug`/`dock_collet_locking_plug`, unified `pla_hw`/`engineering_polymer`/`rev4_universal` profiles, legacy opt-in compatibility helpers, SMA D-holes, button plungers, TPU/rigid feet) and paired `export_printable_part` / `export_step` / `export_assembly_step` exporters |
| `export_bambu_3mf.py` | Rev 4 Production-Locked Bambu Studio X1C `.3mf` slicer profile (`262 °C` ASA / `250 °C` ABS, `100 °C` bed, `0%` Aux, `10%` part fan, `14 mm³/s`, `0.94–0.95` flow ratio) and per-part brim rules (`no_brim` on flat D1 keys/cam pins, `8 mm` outer brim @ `0.10 mm` gap on vertical S2 standoffs/plugs) |
| `verify_enclosure.py` | Automated manifold, boolean collision (`0.000 mm³`), port/vent corridor penetration, bed-adhesion flatness, minimum clearance, floor/post integrity, `--d1-spec-json`, `--s2-spec-json`, and `--stl-dir` / `--step-dir` parity checker, plus importable B-Rep assertion helpers (`assert_dovetail_wing_track`, `assert_dovetail_key_clearance`, `assert_d1_bayonet_kinematics`, `assert_collet_s2_geometry`) |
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
python freecad_runner.py run --script verify_enclosure.py -- check --fcstd Enclosure.FCStd --output verification_report.json
python freecad_runner.py run --script render_views.py -- render --fcstd Enclosure.FCStd --out-dir renders
```

Set `FREECAD_PYTHON=/path/to/freecad-python` if FreeCAD is installed in a non-standard location.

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
