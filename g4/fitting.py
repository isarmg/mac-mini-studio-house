"""Fit the G4 profile using the repository's source and held-out section protocol."""

from pathlib import Path
import json

import numpy as np
from scipy.interpolate import BSpline
from scipy.optimize import minimize

from macfit import PROJECT_ROOT
from macfit.geometry import closest, mask_openings, opening_loops, section
from macfit.io import read_usd, stats
from macfit.settings import PROFILES, PROTOCOL
from .profile import G4Profile


def load_sections(source, config):
    audit, meshes, up, planar = read_usd(source)
    if audit["sha256"] != config["source_sha256"]:
        raise ValueError(f"{source.name}: expected source SHA-256 {config['source_sha256']}")
    if up != 1 or planar != [0, 2]:
        raise ValueError("Expected the profiled Y-up asset")
    [(vertices, face_counts, indices, metadata)] = [
        mesh for path, mesh in meshes.items() if path.endswith("/" + config["shell_leaf"])
    ]
    if metadata["subdivision"] != "none" or metadata["holes"] or metadata["time_samples"]:
        raise ValueError("Expected a static polygonal metal sidewall")
    extents = np.ptp(vertices, axis=0)
    center = (vertices[:, planar].min(0) + vertices[:, planar].max(0)) / 2
    openings, rims = opening_loops(vertices, face_counts, indices)
    if len(openings) != config["expected_openings"] or len(rims) != 2:
        raise ValueError("Sidewall openings or horizontal rims differ from the source protocol")
    scale = config["nominal_width_mm"] / config["design_width_mm"]
    samples = {}
    for role in ("train", "validation", "test"):
        selected = []
        for fraction in PROTOCOL[role + "_heights"]:
            height = vertices[:, 1].min() + fraction * extents[1]
            row = section(vertices, face_counts, indices, height, center)
            masked = mask_openings(row["points"], height, openings, center)
            selected.append(np.abs(row["points"][row["supported"] & ~masked]) * scale)
        samples[role] = np.vstack(selected)
    return samples, {
        "filename": Path(source).name, "sha256": audit["sha256"], "prim": metadata["path"],
        "world_extents_xyz_mm": extents.tolist(), "world_center_xz_mm": center.tolist(),
        "nominal_xy_scale": scale, "opening_count": len(openings),
    }


def fit(source, model):
    config = PROFILES[model]
    samples, source_record = load_sections(source, config)
    name = config["output_folder"]
    half = config["nominal_width_mm"] / 2
    accepted = json.loads((PROJECT_ROOT / "data/fitted_profiles.json").read_text())["profiles"][name]
    reference = BSpline(accepted["knots"], accepted["controls_mm"], accepted["degree"])
    train = samples["train"]
    train = train[train.min(axis=1) > half*PROTOCOL["train_threshold_halfwidth_ratio"]][::2]
    delta = 0.03 * source_record["nominal_xy_scale"]

    def candidate(parameters):
        radius_ratio, arc_fraction = parameters
        return G4Profile(half, float(radius_ratio*half), float(arc_fraction))

    def loss(parameters):
        profile = candidate(parameters)
        if profile.tangent < 0:
            return 1 + profile.tangent**2
        distances = profile.distances(train)
        return float(np.mean(2*delta**2*(np.sqrt(1 + (distances/delta)**2) - 1)))

    setback = np.sqrt(2)*half - np.linalg.norm(reference(0.5))
    trials = []
    for fraction in (0.01, 0.25, 0.60):
        unit = G4Profile(half, 1.0, fraction)
        start_radius = setback / (np.sqrt(2)*half - unit.r45)
        trials.append(minimize(
            loss, [start_radius/half, fraction], method="L-BFGS-B",
            bounds=[(0.06, 0.8), (0., 0.95)],
            options={"ftol": 2e-14, "gtol": 1e-8, "maxiter": 200},
        ))
    normal = [entry for entry in trials if entry.success]
    if not normal:
        raise RuntimeError(f"{name}: profile fit did not converge")
    best = min(normal, key=lambda row: row.fun)
    profile = candidate(best.x)
    if profile.tangent <= 0:
        raise ValueError("The selected G4 fit leaves no straight side")

    scores = {}
    for role, points in samples.items():
        corners = points[points.min(axis=1) > half*PROTOCOL["corner_threshold_halfwidth_ratio"]]
        scores[role] = {
            "heights": PROTOCOL[role + "_heights"],
            "g4": stats(profile.distances(corners)),
            "g3_reference": stats(closest(corners, reference)[0]),
        }
    record = {
        "model": name, "units": "mm", "input": source_record,
        "fit": {
            "objective": "soft-L1 point-to-outline distance on the training sections",
            "training_point_count": len(train), "loss_mm2": float(best.fun),
            "scores": scores,
        },
        "analytic_profile": {
            "nominal_width_mm": 2*half, "radius_mm": profile.radius,
            "arc_fraction_of_quadrant": profile.arc_fraction,
            "transition_length_mm": float(profile.transition_length),
            "straight_tangent_x_mm": float(profile.tangent),
            "transition_join_angle_degrees": float(np.degrees(profile.join_angle)),
            "circle_center_xy_mm": [float(profile.center)] * 2,
            "curvature_law": "kappa(s) = (10*u^3 - 15*u^4 + 6*u^5)/radius; u=s/transition_length",
            "r45_mm": float(profile.r45),
            "r45_difference_from_g3_mm": float(profile.r45 - np.linalg.norm(reference(.5))),
        },
    }
    return profile, record
