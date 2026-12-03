"""Shared planar curves for STEP and native Rhino construction, in millimetres."""

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json

import numpy as np
from numpy.polynomial.legendre import leggauss
from scipy.interpolate import BSpline, make_interp_spline

from .g4 import transition_definition
from .g4_math import curvature_jet
from .config import ROOT


FITTED = ROOT / "data/fitted_profiles.json"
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


def offset_jets(curve, t, wall):
    """Normal offset position and first three normalized-parameter derivatives."""
    point, v, a, b, j = (curve(t, nu=i) for i in range(5))
    def dot(x, y):
        return np.sum(x*y, axis=-1, keepdims=True)

    w = dot(v, v)
    w1, w2 = 2*dot(v, a), 2*(dot(a, a)+dot(v, b))
    w3 = 2*(3*dot(a, b)+dot(v, j))
    h = w**-.5
    h1 = -.5*w**-1.5*w1
    h2 = .75*w**-2.5*w1**2-.5*w**-1.5*w2
    h3 = -1.875*w**-3.5*w1**3+2.25*w**-2.5*w1*w2-.5*w**-1.5*w3
    terms = (v*h, a*h+v*h1, b*h+2*a*h1+v*h2, j*h+3*b*h1+3*a*h2+v*h3)
    return tuple(p+wall*np.stack((q[..., 1], -q[..., 0]), axis=-1)
                 for p, q in zip((point, v, a, b), terms))


def bezier_boundary(model, wall):
    source = FITTED.read_text(encoding="utf-8")
    data = json.loads(source)["profiles"][model]
    points = np.asarray(data["controls_mm"])
    knots = np.asarray(data["knots"])
    if (points.shape != (8, 2) or data["degree"] != 7 or not np.allclose(knots, [0]*8+[1]*8)
            or data["weights"] != [1.0]*8 or not np.array_equal(points, points[::-1, ::-1])):
        raise ValueError("The frozen seven-degree Bézier definition changed")
    base = BSpline(knots, points, 7)
    sample = np.linspace(0., 1., 16385)
    derivatives = [base(sample, nu=j) for j in range(1, 5)]
    k = curvature_jet(*derivatives)
    if (np.linalg.norm(derivatives[0], axis=1).min() <= 0 or k[:, 0].min() < -1e-9
            or (1-wall*k[:, 0]).min() <= 0):
        raise ValueError("Nonregular or nonconvex Bézier offset")
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    evidence = {"fitted_profile_sha256_normalized_lf": digest, "source_model": model, "offset_mm": wall,
                "minimum_offset_regularity": float((1-wall*k[:, 0]).min())}
    if not wall:
        return base, dict(evidence, analytic_offset_max_error_mm=0.0,
                          representation="exact degree-seven Bezier, unit weights")

    boundary = offset_jets(base, np.array([0., 1.]), wall)
    target = offset_jets(base, sample, wall)[0]
    conditions = tuple([(j, boundary[j][i]) for j in range(1, 4)] for i in range(2))
    for count in (33, 65, 129, 257):
        t = np.linspace(0., 1., count)
        spline = make_interp_spline(t, offset_jets(base, t, wall)[0], k=7, bc_type=conditions)
        poles = (spline.c + spline.c[::-1, ::-1])/2
        # Lock known horizontal and vertical control rows at the G3 line joins.
        poles[:4, 1] = boundary[0][0, 1]
        poles[-4:, 0] = boundary[0][-1, 0]
        inner = BSpline(spline.t, poles, spline.k)
        error = float(np.linalg.norm(inner(sample)-target, axis=1).max())
        if error <= 1e-6:
            return inner, dict(evidence, analytic_offset_max_error_mm=error, offset_samples=len(sample),
                               representation="degree-seven B-spline of exact normal offset")
    raise ValueError(f"Could not fit Bézier normal offset to 1e-6 mm: {error}")


@lru_cache(maxsize=12)
def boundary(model, family, wall=0.0):
    if family == "g4":
        _, spline, evidence = transition_definition(model, wall)
        half = Segment.from_spline(spline)
        full = four_corners((half, half.mirrored_reverse()))
    elif family == "bezier7":
        spline, evidence = bezier_boundary(model, wall)
        full = four_corners((Segment.from_spline(spline),))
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
