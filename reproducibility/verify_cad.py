"""Read-only CAD, structural assembly, and STEP geometry verification audit.

Usage (from the repository root):
    python reproducibility/verify_cad.py
    python reproducibility/verify_cad.py --json   # also print machine-readable JSON summary

What it checks (without modifying any CAD, data, or figure files):
  1. Analytical PRIME blade geometry (cad/scripts/blade_geometry_v03.py) vs
     structural/verification/blade_v03_G1_PRIME_verification.json (Gate G1').
  2. 16-blade structural assembly & component verification JSONs in
     structural/verification/ (mates, constraints, clearances, rebuild gates).
  3. Exported CFD derivative STEP files in cad/cfd_derivatives/*.step:
     ISO-10303-21 structure, B-Rep solid/shell/face counts, radial disk
     containment (no v02 radial overshoot), axial span (no false rake), and
     azimuthal sweep extent.

Exit code 0 when all CAD/structural checks pass; 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
CAD_SCRIPTS = ROOT / "cad" / "scripts"
DESIGN_DIR = ROOT / "design"
STRUCT_VER = ROOT / "structural" / "verification"
CFD_STEP_DIR = ROOT / "cad" / "cfd_derivatives"
HIST_STEP_DIR = ROOT / "history" / "superseded_geometry"

sys.path.insert(0, str(CAD_SCRIPTS))
sys.path.insert(0, str(DESIGN_DIR))

from blade_geometry import load_design_table  # noqa: E402
from blade_geometry_v03 import BladeGeometryV03  # noqa: E402

CARTESIAN_RE = re.compile(
    r"#(\d+)\s*=\s*CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*"
    r"([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)\s*\)"
)
VERTEX_RE = re.compile(
    r"#\d+\s*=\s*VERTEX_POINT\s*\(\s*'[^']*'\s*,\s*#(\d+)\s*\)"
)
SCHEMA_RE = re.compile(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'")


def circular_span_deg(angles_deg: np.ndarray) -> float:
    """Minimal arc length [deg] containing all angles on the circle."""
    if len(angles_deg) < 2:
        return 0.0
    ang = np.sort(np.mod(angles_deg, 360.0))
    gaps = np.diff(ang)
    wrap_gap = (360.0 + ang[0]) - ang[-1]
    max_gap = max(float(np.max(gaps)), float(wrap_gap))
    return 360.0 - max_gap


def verify_prime_blade() -> tuple[bool, dict]:
    """Cross-check BladeGeometryV03 analytics against Gate G1' verification JSON."""
    tbl = load_design_table(DESIGN_DIR / "results" / "design_table.csv")
    with open(DESIGN_DIR / "results" / "design_summary.json", encoding="utf-8") as f:
        summ = json.load(f)
    bg = BladeGeometryV03(tbl, summ)
    rep = bg.report()

    ver_path = STRUCT_VER / "blade_v03_G1_PRIME_verification.json"
    with open(ver_path, encoding="utf-8") as f:
        ver = json.load(f)

    ok = True
    diffs = {}
    ref_des = ver["design"]
    for key in (
        "r_root_m",
        "r_tip_m",
        "theta_tip_deg",
        "analytical_volume_one_blade_m3",
        "v02_cartesian_y_sweep_tip_m_FOR_COMPARISON_ONLY",
    ):
        a = float(rep[key])
        b = float(ref_des[key])
        rel = abs(a - b) / max(abs(b), 1e-12)
        diffs[key] = {"computed": a, "recorded": b, "rel_err": rel}
        if rel > 1e-9:
            ok = False

    sweep_err_deg = float(np.abs(bg.realized_sweep_deg() - np.degrees(bg.sweep)).max())
    if sweep_err_deg > 0.25:
        ok = False

    gate_failures = []
    for section_key in ("gate_G1_prime_pre_save", "gate_G1_prime_after_reopen"):
        sec = ver.get(section_key, {})
        for gname, gval in sec.items():
            if isinstance(gval, dict) and "pass" in gval and not gval["pass"]:
                gate_failures.append(f"{section_key}.{gname}")
                ok = False

    if not ver.get("ACCEPTED", False):
        gate_failures.append("ACCEPTED=False")
        ok = False
    if ver.get("save_reopen_volume_delta_pct", 1.0) != 0.0:
        gate_failures.append("save_reopen_volume_delta_pct!=0")
        ok = False

    return ok, {
        "analytic_vs_recorded": diffs,
        "realized_sweep_max_err_deg": sweep_err_deg,
        "gate_failures": gate_failures,
        "accepted": bool(ver.get("ACCEPTED", False)),
    }


def _collect_pass_flags(obj, prefix="") -> list[str]:
    failures = []
    if isinstance(obj, dict):
        if "pass" in obj and obj["pass"] is False:
            failures.append(prefix or "pass")
        if "all_gates_pass" in obj and obj["all_gates_pass"] is False:
            failures.append(f"{prefix}.all_gates_pass" if prefix else "all_gates_pass")
        if "ACCEPTED" in obj and obj["ACCEPTED"] is False:
            failures.append(f"{prefix}.ACCEPTED" if prefix else "ACCEPTED")
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                sub = f"{prefix}.{k}" if prefix else k
                failures.extend(_collect_pass_flags(v, sub))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            if isinstance(item, (dict, list)):
                failures.extend(_collect_pass_flags(item, f"{prefix}[{idx}]"))
    return failures


def verify_structural_assembly() -> tuple[bool, dict]:
    """Verify all JSON gate records in structural/verification/."""
    ok = True
    files_checked = {}

    for path in sorted(STRUCT_VER.glob("*.json")):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        fails = _collect_pass_flags(data)
        if fails:
            ok = False
        files_checked[path.name] = {"failures": fails, "pass": len(fails) == 0}

    asm_path = STRUCT_VER / "rotor_assembly_v02_final_verification.json"
    with open(asm_path, encoding="utf-8") as f:
        asm = json.load(f)

    summary = {
        "n_components": asm["F20_component_count"]["n"],
        "n_mates": asm["F01_mate_inventory"]["n_mates"],
        "n_suppressed_mates": asm["F01_mate_inventory"]["n_suppressed"],
        "n_under_constrained": asm["F03_fully_constrained"]["n_under_constrained"],
        "n_over_constrained": asm["F04_no_over_definition"]["n_over_constrained"],
        "min_blade_to_blade_clearance_m": asm["F14_blade_to_blade_clearance"]["min_true_surface_distance_m"],
        "min_shell_carrier_clearance_mm": 1000.0 * min(asm["F16_shell_carrier_clearance"]["per_station_m"]),
        "min_shell_root_clearance_mm": 1000.0 * min(asm["F16b_shell_root_clearance"]["per_station_m"]),
        "cutout_stations_open": asm["F17_cutout_alignment"]["stations_with_open_passage"],
        "all_gates_pass": bool(asm.get("all_gates_pass", False)),
    }

    if (
        summary["n_mates"] != 99
        or summary["n_suppressed_mates"] != 0
        or summary["n_under_constrained"] != 0
        or summary["n_over_constrained"] != 0
        or summary["cutout_stations_open"] != 16
        or not summary["all_gates_pass"]
    ):
        ok = False

    return ok, {"assembly_summary": summary, "verification_files": files_checked}


def audit_step_file(path: pathlib.Path, enforce_v03_bounds: bool = True) -> dict:
    """Parse an ISO-10303-21 STEP file and inspect B-Rep counts and envelope."""
    text = path.read_text(encoding="utf-8", errors="ignore")
    has_iso_header = "ISO-10303-21;" in text[:200]
    has_iso_footer = "END-ISO-10303-21;" in text[-200:]
    schema_m = SCHEMA_RE.search(text)
    schema = schema_m.group(1) if schema_m else "UNKNOWN"

    n_solids = len(re.findall(r"\bMANIFOLD_SOLID_BREP\b", text))
    n_shells = len(re.findall(r"\bCLOSED_SHELL\b", text))
    n_faces = len(re.findall(r"\bADVANCED_FACE\b", text))
    n_bsurf = len(re.findall(r"\bB_SPLINE_SURFACE", text))

    pts_by_id = {}
    for pid, xs, ys, zs in CARTESIAN_RE.findall(text):
        pts_by_id[pid] = (float(xs), float(ys), float(zs))

    vertex_ids = VERTEX_RE.findall(text)
    vertex_coords = [pts_by_id[vid] for vid in vertex_ids if vid in pts_by_id]
    if vertex_coords:
        coords_mm = np.asarray(vertex_coords, dtype=float)
        coord_basis = "VERTEX_POINT"
    else:
        non_origin = [c for c in pts_by_id.values() if (c[0] ** 2 + c[1] ** 2) > 1.0]
        coords_mm = np.asarray(non_origin, dtype=float)
        coord_basis = "CARTESIAN_POINT"

    if len(coords_mm) == 0:
        return {
            "file": path.name,
            "pass": False,
            "error": "No valid 3D coordinates found in STEP file",
        }

    coords_m = coords_mm / 1000.0
    radii_m = np.hypot(coords_m[:, 0], coords_m[:, 1])
    z_m = coords_m[:, 2]
    r_min_m = float(np.min(radii_m))
    r_max_m = float(np.max(radii_m))
    z_span_m = float(np.max(z_m) - np.min(z_m))
    theta_span_deg = circular_span_deg(np.degrees(np.arctan2(coords_m[:, 1], coords_m[:, 0])))

    issues = []
    if not (has_iso_header and has_iso_footer):
        issues.append("invalid ISO-10303-21 framing")
    if n_solids < 1 or n_shells < 1 or n_faces < 1:
        issues.append(f"incomplete B-Rep (solids={n_solids}, shells={n_shells}, faces={n_faces})")
    if enforce_v03_bounds:
        if r_max_m > 1.75:
            issues.append(f"radial overshoot r_max={r_max_m:.4f} m > 1.75 m")
        if not (0.50 <= r_min_m <= 0.60):
            issues.append(f"unexpected root radius r_min={r_min_m:.4f} m")
        if z_span_m > 0.35:
            issues.append(f"excessive axial span z_span={z_span_m:.4f} m > 0.35 m")

    return {
        "file": path.name,
        "schema": schema,
        "coord_basis": coord_basis,
        "n_solids": n_solids,
        "n_closed_shells": n_shells,
        "n_faces": n_faces,
        "n_bspline_surfaces": n_bsurf,
        "r_min_m": round(r_min_m, 5),
        "r_max_m": round(r_max_m, 5),
        "z_span_m": round(z_span_m, 5),
        "azimuth_span_deg": round(theta_span_deg, 2),
        "issues": issues,
        "pass": len(issues) == 0,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only CAD & structural verification audit.")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout.")
    args = parser.parse_args(argv)

    prime_ok, prime_info = verify_prime_blade()
    asm_ok, asm_info = verify_structural_assembly()

    step_results = []
    steps_ok = True
    for p in sorted(CFD_STEP_DIR.glob("*.step")):
        res = audit_step_file(p, enforce_v03_bounds=True)
        step_results.append(res)
        steps_ok &= res["pass"]

    hist_results = []
    if HIST_STEP_DIR.exists():
        for p in sorted(HIST_STEP_DIR.glob("*.step")):
            hist_results.append(audit_step_file(p, enforce_v03_bounds=False))

    all_ok = prime_ok and asm_ok and steps_ok and len(step_results) > 0

    if args.json:
        print(
            json.dumps(
                {
                    "all_pass": all_ok,
                    "prime_blade": {"pass": prime_ok, **prime_info},
                    "structural_assembly": {"pass": asm_ok, **asm_info},
                    "cfd_derivative_steps": step_results,
                    "historical_steps": hist_results,
                },
                indent=2,
            )
        )
        return 0 if all_ok else 1

    print("=" * 84)
    print("BA-OF-01  CAD & STRUCTURAL VERIFICATION AUDIT (read-only)")
    print("=" * 84)
    print(f"[1] PRIME Blade (BladeGeometryV03 vs Gate G1'): {'PASS' if prime_ok else 'FAIL'}")
    print(f"    realized sweep max err = {prime_info['realized_sweep_max_err_deg']:.6f} deg")
    for k, d in prime_info["analytic_vs_recorded"].items():
        print(f"    {k:<46} rel_err = {d['rel_err']:.2e}")

    asum = asm_info["assembly_summary"]
    print(f"\n[2] 16-Blade Structural Assembly (Gates F01-F21): {'PASS' if asm_ok else 'FAIL'}")
    print(
        f"    components={asum['n_components']}  mates={asum['n_mates']} "
        f"(suppressed={asum['n_suppressed_mates']})  "
        f"under/over_constrained={asum['n_under_constrained']}/{asum['n_over_constrained']}"
    )
    print(
        f"    min blade-to-blade={asum['min_blade_to_blade_clearance_m']:.4f} m  "
        f"shell-carrier={asum['min_shell_carrier_clearance_mm']:.2f} mm  "
        f"shell-root={asum['min_shell_root_clearance_mm']:.2f} mm"
    )

    print(f"\n[3] Exported CFD STEP Geometry Audit ({len(step_results)} files): {'PASS' if steps_ok else 'FAIL'}")
    print(f"    {'STEP file':<46} {'Faces':>5} {'r_min':>7} {'r_max':>7} {'z_span':>7} {'az_deg':>7} {'status'}")
    for r in step_results:
        status = "OK" if r["pass"] else "FAIL: " + "; ".join(r["issues"])
        print(
            f"    {r['file']:<46} {r.get('n_faces', 0):>5} "
            f"{r.get('r_min_m', float('nan')):>7.4f} {r.get('r_max_m', float('nan')):>7.4f} "
            f"{r.get('z_span_m', float('nan')):>7.4f} {r.get('azimuth_span_deg', float('nan')):>7.2f} {status}"
        )

    if hist_results:
        print("\n[4] Historical Superseded STEP Files (informational):")
        for r in hist_results:
            print(
                f"    {r['file']:<46} faces={r.get('n_faces', 0)}  "
                f"r=[{r.get('r_min_m', 0):.4f}, {r.get('r_max_m', 0):.4f}] m  "
                f"z_span={r.get('z_span_m', 0):.4f} m"
            )

    print("\nALL CAD & STRUCTURAL CHECKS PASS" if all_ok else "\nCAD / STRUCTURAL CHECK FAILURES DETECTED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
