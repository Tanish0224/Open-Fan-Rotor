"""Read-only aerothermal, mesh quality, y+, and trailing-edge resolution audit.

Usage (from the repository root):
    python reproducibility/verify_aerothermal.py
    python reproducibility/verify_aerothermal.py --json

What it checks (without modifying any data or result files):
  1. Design compressibility & Prandtl-Glauert validity flags for v03 and v06
     BEM families (design/results/design_summary*.json).
  2. Per-case mesh quality across cfd_campaign/ (and history/no_result_cases/):
     minimum orthogonal quality (> 0), low-quality cell counts, and cell-count
     drift relative to reference case V08.
  3. Wall-treatment y+ diagnostics (blade_yplus_node_statistics_*.json) against
     the standard wall-function ceiling (y+ <= 300).
  4. CAD-vs-meshed trailing-edge resolution (te_thickness_*.json) relative to the
     7.24 mm mesh size floor.

Exit code 0 if all recorded meshes have positive orthogonal quality and design
summaries load cleanly; 1 if a degenerate mesh (min_ortho <= 0) or missing
design summary is encountered.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DESIGN_RES = ROOT / "design" / "results"
CAMPAIGN_DIR = ROOT / "cfd_campaign"
NO_RESULT_DIR = ROOT / "history" / "no_result_cases"
V08_REF_CELLS = 6575649


def load_json(path: pathlib.Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def audit_design_families() -> tuple[bool, list[dict]]:
    ok = True
    out = []
    for tag, fname in (("v03", "design_summary.json"), ("v06", "design_summary_v06.json")):
        p = DESIGN_RES / fname
        if not p.exists():
            ok = False
            out.append({"family": tag, "error": f"missing {fname}"})
            continue
        d = load_json(p)
        op = d["operating_point"]
        atm = d["atmosphere"]
        vf = d["validity_flags"]
        perf = d["performance"]
        out.append({
            "family": tag,
            "T_K": atm["T_K"],
            "p_Pa": atm["p_Pa"],
            "V0_ms": op["V0_ms"],
            "M_tip_rot": op["mach_tip_ROTATIONAL"],
            "M_tip_hel": op["mach_tip_HELICAL"],
            "max_M_normal": vf["max_M_normal"],
            "pg_outside": vf["stations_outside_PG_validity"],
            "n_stations": vf["n_stations"],
            "eta_bem": perf["eta_bem_minimum_induced_loss"],
            "eta_ideal": perf["eta_actuator_disk_ideal_CEILING"],
        })
    return ok, out


def audit_campaign_cases() -> tuple[bool, list[dict], list[dict]]:
    ok = True
    rows = []
    for case_dir in sorted(p for p in CAMPAIGN_DIR.iterdir() if p.is_dir()):
        mesh_files = sorted(case_dir.glob("*_vol_orthoquality.json"))
        yplus_files = sorted(case_dir.glob("blade_yplus_node_statistics_*.json"))
        te_files = sorted(case_dir.glob("te_thickness_*.json"))

        rec = {"case": case_dir.name}
        if mesh_files:
            m = load_json(mesh_files[0])
            n_cells = int(m["n_cells"])
            min_q = float(m["min_orthogonal_quality"])
            if min_q <= 0.0:
                ok = False
            rec.update({
                "n_cells": n_cells,
                "cell_delta_vs_v08_pct": round(100.0 * (n_cells - V08_REF_CELLS) / V08_REF_CELLS, 2),
                "min_ortho_quality": min_q,
                "n_below_0.01": int(m.get("n_below_0.01", 0)),
                "ortho_p50": float(m.get("percentiles", {}).get("50", float("nan"))),
            })

        if yplus_files:
            yp = load_json(yplus_files[0])
            rec.update({
                "yplus_median": float(yp["median"]),
                "yplus_p95": float(yp["p95"]),
                "yplus_frac_gt_300": float(yp["fraction_above_300"]),
            })

        if te_files:
            te = load_json(te_files[0])
            intended = te.get("intended_te_frac")
            measured = float(te["outboard_mean_te_over_c"])
            stations = te.get("stations", [])
            outboard_cells = [s["cells_across"] for s in stations if s.get("r_over_R", 0) >= 0.70]
            min_cells = min(outboard_cells) if outboard_cells else None
            rec.update({
                "te_cad_c": intended,
                "te_mesh_c": round(measured, 4),
                "te_inflation_pct": round(100.0 * (measured - intended) / intended, 1) if intended else None,
                "te_min_outboard_cells": round(min_cells, 2) if min_cells is not None else None,
            })

        rows.append(rec)

    no_res = []
    if NO_RESULT_DIR.exists():
        for mf in sorted(NO_RESULT_DIR.glob("*_vol_orthoquality.json")):
            m = load_json(mf)
            n_cells = int(m["n_cells"])
            min_q = float(m["min_orthogonal_quality"])
            if min_q <= 0.0:
                ok = False
            no_res.append({
                "file": mf.name,
                "n_cells": n_cells,
                "cell_delta_vs_v08_pct": round(100.0 * (n_cells - V08_REF_CELLS) / V08_REF_CELLS, 2),
                "min_ortho_quality": min_q,
            })

    return ok, rows, no_res


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only aerothermal & mesh quality audit.")
    parser.add_argument("--json", action="store_true", help="Print JSON report to stdout.")
    args = parser.parse_args(argv)

    des_ok, des_rows = audit_design_families()
    mesh_ok, case_rows, no_res_rows = audit_campaign_cases()
    all_ok = des_ok and mesh_ok

    if args.json:
        print(
            json.dumps(
                {
                    "all_pass": all_ok,
                    "design_families": des_rows,
                    "cfd_cases": case_rows,
                    "no_result_meshes": no_res_rows,
                },
                indent=2,
            )
        )
        return 0 if all_ok else 1

    print("=" * 94)
    print("BA-OF-01  AEROTHERMAL, MESH QUALITY & TRAILING-EDGE RESOLUTION AUDIT (read-only)")
    print("=" * 94)

    print("[1] BEM Design Compressibility & Prandtl-Glauert Validity")
    for r in des_rows:
        if "error" in r:
            print(f"    {r['family']}: ERROR {r['error']}")
            continue
        print(
            f"    {r['family']:<4} ISA T={r['T_K']:.2f} K  p={r['p_Pa']:.1f} Pa  "
            f"M_tip_hel={r['M_tip_hel']:.4f} (>1 supersonic)  "
            f"PG_outside={r['pg_outside']}/{r['n_stations']} stations  "
            f"eta_BEM={r['eta_bem']:.4f}"
        )

    print("\n[2] CFD Mesh Quality, Wall y+ (>300 flag), & CAD-vs-Mesh Trailing Edge")
    print(
        f"    {'Case':<26} {'Cells':>9} {'dV08%':>6} {'MinOrtho':>8} "
        f"{'y+med':>6} {'y+>300':>7} {'TE_cad':>7} {'TE_msh':>7} {'TE+%' :>6}"
    )
    for r in case_rows:
        cells = f"{r['n_cells']:,}" if "n_cells" in r else "-"
        dv08 = f"{r['cell_delta_vs_v08_pct']:+.1f}" if "cell_delta_vs_v08_pct" in r else "-"
        mo = f"{r['min_ortho_quality']:.5f}" if "min_ortho_quality" in r else "-"
        yp = f"{r['yplus_median']:.1f}" if "yplus_median" in r else "-"
        yp3 = f"{100*r['yplus_frac_gt_300']:.1f}%" if "yplus_frac_gt_300" in r else "-"
        tc = f"{r['te_cad_c']:.4f}" if r.get("te_cad_c") is not None else "-"
        tm = f"{r['te_mesh_c']:.4f}" if r.get("te_mesh_c") is not None else "-"
        ti = f"{r['te_inflation_pct']:+.1f}" if r.get("te_inflation_pct") is not None else "-"
        print(
            f"    {r['case']:<26} {cells:>9} {dv08:>6} {mo:>8} "
            f"{yp:>6} {yp3:>7} {tc:>7} {tm:>7} {ti:>6}"
        )

    if no_res_rows:
        print("\n[3] Unsolved Meshes (history/no_result_cases/)")
        for r in no_res_rows:
            print(
                f"    {r['file']:<38} cells={r['n_cells']:,} ({r['cell_delta_vs_v08_pct']:+.1f}% vs V08)  "
                f"min_ortho={r['min_ortho_quality']:.5f}"
            )

    print("\nAUDIT COMPLETE: all recorded meshes have positive orthogonal quality" if all_ok
          else "\nAUDIT FLAG: missing design data or degenerate mesh (min_ortho <= 0)")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
