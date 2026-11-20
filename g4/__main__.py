"""Generate a separate G4 STEP version from the profiled Apple USDZ assets."""

import argparse
import json
from pathlib import Path
import tempfile

import numpy as np

from macfit import PROJECT_ROOT
from .cad import Boundary, export_profile, export_solid
from .fitting import fit
from .profile import DEGREE, transition_spline


HEIGHTS = {"mini": 50.0, "studio": 95.0}
DEFAULT_OUTPUT = PROJECT_ROOT / "results" / "g4"
G3_SOURCE_REVISION = "6dfb4727df778becc464c70e03f2d69fc80bdcd5"


def build(source, model, output):
    profile, report = fit(source, model)
    name = report["model"] + "-g4"
    folder = output / name
    folder.mkdir()
    test = report["fit"]["scores"]["test"]["g4"]
    print(f"{name}: test RMS {test['rms_mm']:.6f} mm", flush=True)
    boundaries = {}
    definitions = {}
    for offset in (0.0, 2.0, 3.0):
        spline, check = transition_spline(profile, offset)
        boundaries[offset] = Boundary(profile, spline, offset)
        definitions[f"{offset:g}mm"] = {
            "offset_mm": offset, "degree": DEGREE,
            "transition_knots": spline.t.tolist(), "transition_controls_xy_mm": spline.c.tolist(),
            "straight_y_mm": profile.half_width-offset, "circle_radius_mm": profile.radius-offset,
            "fit_to_analytic_offset": check,
        }
    report["g3_reference_commit"] = G3_SOURCE_REVISION
    report["cad_definition"] = definitions
    report["cad_models"] = []
    for offset, boundary in boundaries.items():
        filename = f"{name}-outline-{('outer' if not offset else f'inner-{offset:g}mm')}.stp"
        report["cad_models"].append(export_profile(boundary, folder / filename))
    for label, height, offset in (
        ("solid", HEIGHTS[model], None), ("slab-1mm", 1.0, None),
        ("shell-2mm", HEIGHTS[model], 2.0), ("shell-3mm", HEIGHTS[model], 3.0),
    ):
        record = export_solid(
            boundaries[0.0], height, boundaries.get(offset), folder / f"{name}-{label}.stp"
        )
        report["cad_models"].append(record)
        print(f"{name}: {label} STEP readback passed", flush=True)
    analytic_error_outer = definitions["0mm"]["fit_to_analytic_offset"]["same_parameter_max_error_mm"]
    report["sampled_wall_offset_error_bound_mm"] = {
        f"{d:g}mm": analytic_error_outer
        + definitions[f"{d:g}mm"]["fit_to_analytic_offset"]["same_parameter_max_error_mm"]
        for d in (2., 3.)
    }
    (folder / "validation.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mini-usdz", type=Path)
    parser.add_argument("--studio-usdz", type=Path)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    inputs = {
        model: path.resolve() for model, path in
        [("mini", args.mini_usdz), ("studio", args.studio_usdz)] if path is not None
    }
    if not inputs:
        parser.error("Supply --mini-usdz, --studio-usdz, or both")
    for path in inputs.values():
        if not path.is_file():
            parser.error(f"USDZ file does not exist: {path}")
    output = args.output.resolve()
    if output.exists():
        parser.error(f"Choose a new output directory: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".g4-", dir=output.parent) as temp:
        delivery = Path(temp) / "delivery"
        delivery.mkdir()
        for model, path in inputs.items():
            build(path, model, delivery)
        delivery.rename(output)
    print(output, flush=True)


if __name__ == "__main__":
    main()
