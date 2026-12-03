"""The two selected G4 plan outlines and their CAD spline definitions."""

from functools import lru_cache

import numpy as np

from .g4_math import (
    CHECK_QUADRATURE,
    CURVATURE_TOLS,
    G4Profile,
    POINT_TOL_MM,
    TANGENT_TOL,
    curvature_jet,
    transition_spline,
)


# Mini keeps the original G3 tangent points. Studio uses the refitted G4
# tangent points for the chosen zero central arc profile. All lengths are mm.
SELECTED_OUTLINES = {
    "mac-mini": (127.0, 39.44226214541186),
    "mac-studio": (197.0, 48.44507211747836),
}


@lru_cache(maxsize=2)
def selected_profile(model):
    """Set the final no-central-arc law by outer width and tangent setback."""
    width, setback = SELECTED_OUTLINES[model]
    half_width = width / 2
    unit = G4Profile(half_width, 1.0, 0.0)
    x, y = unit.transition_end
    return G4Profile(half_width, float(setback / (x-y)), 0.0)


def _verify_transition(profile, spline, offset):
    """Validate the line join, mirrored midpoint, and regular convex half."""
    u = np.linspace(0, 1, 16385)
    value, first, second, third, fourth = [spline(u, nu=j) for j in range(5)]
    speeds = np.linalg.norm(first, axis=1)
    tangents = first / speeds[:, None]
    curvatures = curvature_jet(first, second, third, fourth)
    # Reflection swaps x and y and reverses traversal. The curvature is
    # unchanged; its odd arc-length derivatives change sign.
    midpoint_gap = float(np.linalg.norm(value[-1] - value[-1, ::-1]))
    midpoint_tangent = float(np.linalg.norm(tangents[-1] + tangents[-1, ::-1]))
    midpoint_jets = np.abs(curvatures[-1] * [0., 2., 0.])
    start_gap = float(np.linalg.norm(value[0] - [profile.tangent, profile.half_width-offset]))
    start_tangent = float(np.linalg.norm(tangents[0] - [1., 0.]))
    start_jets = np.abs(curvatures[0])
    exact = profile.position(u, offset, quadrature=CHECK_QUADRATURE)
    distance_error = float(np.linalg.norm(value-exact, axis=1).max())
    if (
        not np.all(np.isfinite(curvatures))
        or speeds.min() <= 0
        or first[:, 0].min() < -1e-8
        or first[:, 1].max() > 1e-8
        or curvatures[:, :2].min() < -1e-8
        or max(start_gap, midpoint_gap, distance_error) > POINT_TOL_MM
        or max(start_tangent, midpoint_tangent) > TANGENT_TOL
        or np.any(np.maximum(start_jets, midpoint_jets) > CURVATURE_TOLS)
    ):
        raise ValueError("Selected G4 CAD curve fails its joint or convexity checks")
    return {
        "sample_count": len(u),
        "maximum_same_parameter_error_mm": distance_error,
        "minimum_parameter_speed_mm": float(speeds.min()),
        "minimum_curvature_per_mm": float(curvatures[:, 0].min()),
        "maximum_curvature_per_mm": float(curvatures[:, 0].max()),
        "minimum_curvature_derivative_per_mm2": float(curvatures[:, 1].min()),
        "line_joint_position_gap_mm": start_gap,
        "line_joint_tangent_jump": start_tangent,
        "line_joint_curvature_jet_errors": start_jets.tolist(),
        "mirrored_joint_position_gap_mm": midpoint_gap,
        "mirrored_joint_tangent_jump": midpoint_tangent,
        "mirrored_joint_curvature_jet_errors": midpoint_jets.tolist(),
        "minimum_analytic_offset_regularity": 1-offset/profile.radius,
    }


def transition_definition(model, offset=0.0):
    """Return (analytic law, half-transition BSpline, JSON-ready evidence).

    The upper straight joins this half-transition at parameter zero. Reflect
    its control points across x=y and reverse them for the other half of the
    corner. Join the four rotations with straight lines. An inner wall uses
    the exact normal offset as the target for the same construction.
    """
    offset = float(offset)
    profile = selected_profile(model)
    spline, fit = transition_spline(profile, offset)
    verification = _verify_transition(profile, spline, offset)
    return profile, spline, {
        "model": model,
        "offset_mm": offset,
        "analytic_profile": {
            "nominal_width_mm": 2*profile.half_width,
            "tangent_setback_mm": SELECTED_OUTLINES[model][1],
            "straight_tangent_x_mm": float(profile.tangent),
            "central_arc_fraction": profile.arc_fraction,
            "peak_curvature_radius_mm": profile.radius,
            "half_transition_arc_length_mm": float(profile.transition_length),
            "half_transition_turn_degrees": 45,
            "analytic_offset_arc_length_mm": float(profile.transition_length - offset*np.pi/4),
            "line_to_transition_xy_mm": profile.position(0.0, offset).tolist(),
            "mirror_joint_xy_mm": profile.position(1.0, offset).tolist(),
        },
        "degree": int(spline.k),
        "transition_knots": spline.t.tolist(),
        "transition_controls_xy_mm": spline.c.tolist(),
        "transition_weights": [1.0] * len(spline.c),
        "straight_y_mm": profile.half_width-offset,
        "fit_to_analytic_offset": fit,
        "joint_and_regularity_verification": verification,
    }
