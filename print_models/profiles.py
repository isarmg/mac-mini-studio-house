"""Shared planar curves for STEP and native Rhino construction, in millimetres."""

from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from numpy.polynomial.legendre import leggauss
from scipy.interpolate import BSpline

from .g4 import transition_definition
from .g4_math import curvature_jet


ROTATE = np.array([[0, 1], [-1, 0]])
GAUSS_X, GAUSS_W = leggauss(24)


@dataclass(frozen=True)
class Segment:
    """Unit-weight clamped B-spline on [0, 1], including degree-one lines."""

    degree: int
    points: np.ndarray
    knots: np.ndarray

    @classmethod
    def from_spline(cls, curve):
        return cls(int(curve.k), curve.c, curve.t)

    @classmethod
    def line(cls, a, b):
        return cls(1, np.array([a, b]), np.array([0.0, 0.0, 1.0, 1.0]))

    def xy(self, t, derivative=0):
        return BSpline(self.knots, self.points, self.degree)(t, nu=derivative)

    def transformed(self, matrix):
        return Segment(self.degree, self.points @ matrix.T, self.knots)

    def mirrored_reverse(self):
        return Segment(self.degree, self.points[::-1, ::-1].copy(), 1-self.knots[::-1])

    def as_json(self):
        return {"degree": self.degree, "poles_mm": self.points.tolist(), "knots": self.knots.tolist()}

    def area_length(self):
        knots = np.unique(self.knots)
        low, high = knots[:-1, None], knots[1:, None]
        half = (high-low) / 2
        t = (low+high)/2 + half*GAUSS_X
        points, tangent = self.xy(t), self.xy(t, 1)
        cross = points[..., 0]*tangent[..., 1] - points[..., 1]*tangent[..., 0]
        return (float(np.sum((half*GAUSS_W)*cross)/2),
                float(np.sum((half*GAUSS_W)*np.linalg.norm(tangent, axis=-1))))


def four_corners(first):
    corners = [tuple(s.transformed(np.linalg.matrix_power(ROTATE, i)) for s in first) for i in range(4)]
    output = []
    for i, corner in enumerate(corners):
        output.extend(corner)
        output.append(Segment.line(corner[-1].points[-1], corners[(i+1) % 4][0].points[0]))
    return tuple(output)


def bezier_spans(segment):
    """Insert interior knots to degree multiplicity and extract each Bézier span."""
    degree = segment.degree
    knots, multiplicities = np.unique(segment.knots, return_counts=True)
    curve = BSpline(segment.knots, segment.points, degree)
    for knot, multiplicity in zip(knots[1:-1], multiplicities[1:-1]):
        if multiplicity < degree:
            curve = curve.insert_knot(knot, degree - multiplicity)
    local_knots = np.repeat([0.0, 1.0], degree + 1)
    return tuple(
        Segment(degree, curve.c[i*degree:i*degree+degree+1].copy(), local_knots)
        for i in range(len(knots) - 1)
    )


def bezier_boundary(model, wall):
    source, source_evidence = boundary(model, "g4", wall)
    pieces = []
    position_error = 0.0
    half_length_error = 0.0
    jet_errors = np.zeros(3)
    sample = np.linspace(0.0, 1.0, 257)
    for segment in source:
        if segment.degree == 1:
            pieces.append(segment)
            continue
        spans = bezier_spans(segment)
        pieces.extend(spans)
        half_length_error = max(
            half_length_error,
            abs(sum(span.area_length()[1] for span in spans) - segment.area_length()[1]),
        )
        t = np.unique(segment.knots)
        for low, high, span in zip(t[:-1], t[1:], spans, strict=True):
            parent_parameter = low + sample*(high-low)
            position_error = max(
                position_error,
                float(np.linalg.norm(segment.xy(parent_parameter) - span.xy(sample), axis=1).max()),
            )
            original = curvature_jet(*(segment.xy(parent_parameter, j) for j in range(1, 5)))
            current = curvature_jet(*(span.xy(sample, j) for j in range(1, 5)))
            jet_errors = np.maximum(jet_errors, np.max(np.abs(current-original), axis=0))
    if max(position_error, half_length_error) > 1e-10 or jet_errors.max() > 1e-8:
        raise ValueError(f"The Bézier spans differ from the G4 source for {model}, offset {wall}")
    evidence = {
        **{k: v for k, v in source_evidence.items() if k != "segments"},
        "source_family": "g4",
        "representation": "unit-weight degree-seven Bezier spans extracted from the G4 CAD spline",
        "bezier_decomposition": {
            "samples_per_span": len(sample),
            "spans_per_half_corner": source_evidence["fit_to_analytic_offset"]["spans"],
            "max_position_difference_mm": position_error,
            "max_half_corner_length_difference_mm": half_length_error,
            "max_curvature_arc_jet_differences": jet_errors.tolist(),
        },
    }
    return tuple(pieces), evidence


@lru_cache(maxsize=12)
def boundary(model, family, wall=0.0):
    if family == "g4":
        _, spline, evidence = transition_definition(model, wall)
        half = Segment.from_spline(spline)
        full = four_corners((half, half.mirrored_reverse()))
    elif family == "bezier7":
        full, evidence = bezier_boundary(model, wall)
    else:
        raise ValueError(f"Unknown profile family: {family}")
    sample = np.linspace(0., 1., 4097)
    min_curvature = 0.0
    for segment, nxt in zip(full, full[1:]+full[:1]):
        if np.linalg.norm(segment.points[-1]-nxt.points[0]) > 1e-11:
            raise ValueError("Profile segments have a gap")
        if segment.degree > 1:
            jets = [segment.xy(sample, derivative=j) for j in range(1, 5)]
            if np.linalg.norm(jets[0], axis=1).min() <= 0:
                raise ValueError("Nonregular profile segment")
            min_curvature = min(min_curvature, float(curvature_jet(*jets)[:, 0].min()))
    if min_curvature < -1e-8:
        raise ValueError("Profile boundary is not convex")
    area, perimeter = np.sum([segment.area_length() for segment in full], axis=0)
    return full, {**evidence, "area_mm2": float(abs(area)), "perimeter_mm": float(perimeter),
                  "minimum_sampled_curvature_per_mm": min_curvature,
                  "segments_ccw": False, "segments": [segment.as_json() for segment in full]}
