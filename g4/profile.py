"""Arc-length curvature law and a CAD representation with constrained joints."""

from dataclasses import dataclass
from functools import cached_property

import numpy as np
from numpy.polynomial.legendre import leggauss
from scipy.interpolate import BSpline
from scipy.spatial import cKDTree


DEGREE = 7
POINT_TOL_MM = 1e-5
TANGENT_TOL = 1e-8
CURVATURE_TOLS = np.array([1e-8, 1e-8, 1e-8])
QUADRATURE = leggauss(24)
CHECK_QUADRATURE = leggauss(48)


@dataclass(frozen=True)
class G4Profile:
    half_width: float
    radius: float
    arc_fraction: float

    @property
    def join_angle(self):
        return (1 - self.arc_fraction) * np.pi / 4

    @property
    def transition_length(self):
        return 2 * self.join_angle * self.radius

    def angle(self, u):
        return self.join_angle * u**4 * (5 - 6*u + 2*u**2)

    def integrated_tangent(self, u, quadrature):
        nodes, weights = quadrature
        stations = np.asarray(u)[..., None] * (1 + nodes) / 2
        theta = self.angle(stations)
        along = np.stack([np.cos(theta) @ weights, -np.sin(theta) @ weights], axis=-1)
        return along * (self.transition_length * np.asarray(u)[..., None] / 2)

    @cached_property
    def transition_end(self):
        return self.integrated_tangent(1.0, QUADRATURE)

    @cached_property
    def tangent(self):
        x, y = self.transition_end
        beta = self.join_angle
        return self.half_width - (x - y + self.radius * (np.cos(beta) - np.sin(beta)))

    @cached_property
    def center(self):
        return self.half_width + self.transition_end[1] - self.radius * np.cos(self.join_angle)

    @property
    def r45(self):
        return np.sqrt(2) * self.center + self.radius

    def position(self, u, offset=0.0, *, quadrature=QUADRATURE):
        points = self.integrated_tangent(u, quadrature) + [self.tangent, self.half_width]
        if offset:
            theta = self.angle(np.asarray(u))
            points += offset * np.stack([-np.sin(theta), -np.cos(theta)], axis=-1)
        return points

    def arc(self, theta, offset=0.0):
        return self.center + (self.radius - offset) * np.stack(
            [np.sin(theta), np.cos(theta)], axis=-1
        )

    def jets(self, u, offset=0.0):
        """Position and derivatives through order four in the normalized parameter u."""
        u = np.asarray(u, dtype=float)
        length = self.transition_length
        theta = self.angle(u)
        tangent = np.stack([np.cos(theta), -np.sin(theta)], axis=-1)
        normal = np.stack([-np.sin(theta), -np.cos(theta)], axis=-1)
        k = (u**3 * (10 - 15*u + 6*u**2) / self.radius)[..., None]
        k_s = (30*u**2 * (1-u)**2 / (self.radius * length))[..., None]
        k_ss = (60*u * (1-u) * (1-2*u) / (self.radius * length**2))[..., None]
        k_sss = (60*(1 - 6*u + 6*u**2) / (self.radius * length**3))[..., None]
        speed = 1 - offset*k
        return (
            self.position(u, offset),
            length * speed * tangent,
            length**2 * (-offset*k_s*tangent + speed*k*normal),
            length**3 * ((-offset*k_ss - speed*k**2)*tangent + (1-3*offset*k)*k_s*normal),
            length**4 * (
                (-offset*k_sss + (6*offset*k**2-3*k)*k_s)*tangent
                + ((1-4*offset*k)*k_ss - 3*offset*k_s**2 - speed*k**3)*normal
            ),
        )

    def distances(self, points):
        """Project nominal observations onto the line, transition and half-circle."""
        # Reflect into the half of the quadrant containing the upper straight.
        x, y = np.sort(np.abs(points), axis=1).T
        query = np.c_[x, y]
        grid = np.linspace(0, 1, 129)
        u = grid[cKDTree(self.position(grid)).query(query)[1]]
        length = self.transition_length
        for _ in range(6):
            r = self.position(u)
            theta = self.angle(u)
            v = length * np.c_[np.cos(theta), -np.sin(theta)]
            curvature = u**3 * (10 - 15*u + 6*u**2) / self.radius
            a = length**2 * curvature[:, None] * np.c_[-np.sin(theta), -np.cos(theta)]
            delta = r - query
            derivative = np.sum(delta*v, axis=1)
            denominator = length**2 + np.sum(delta*a, axis=1)
            u = np.clip(u - np.clip(derivative / np.maximum(denominator, 1e-12), -.05, .05), 0, 1)
        on_line = np.c_[x.clip(0, self.tangent), np.full(len(x), self.half_width)]
        angle = np.arctan2(x - self.center, y - self.center).clip(self.join_angle, np.pi/4)
        choices = np.stack([on_line, self.position(u), self.arc(angle)])
        return np.linalg.norm(choices - query, axis=-1).min(axis=0)


def curvature_jet(v, a, j, b):
    """Clockwise-positive curvature and its first two arc-length derivatives."""
    def cross(p, q):
        return p[..., 0]*q[..., 1] - p[..., 1]*q[..., 0]

    speed = np.linalg.norm(v, axis=-1)
    va, vj = cross(v, a), cross(v, j)
    second = cross(a, j) + cross(v, b)
    dot = np.sum(v*a, axis=-1)
    dot_derivative = np.sum(a*a + v*j, axis=-1)
    return np.stack([
        -va/speed**3,
        -vj/speed**4 + 3*va*dot/speed**6,
        -second/speed**5 + (7*vj*dot + 3*va*dot_derivative)/speed**7 - 18*va*dot**2/speed**9,
    ], axis=-1)


def transition_spline(profile, offset):
    """Approximate the integral while pinning both endpoint jets through order four."""
    if not 0 <= offset < min(profile.radius, profile.half_width):
        raise ValueError("The normal offset crosses the radius of curvature or outline center")
    sample = np.linspace(0.0, 1.0, 513)
    check = np.linspace(0.0, 1.0, 4097)
    reference = profile.position(check, offset, quadrature=CHECK_QUADRATURE)
    jets = profile.jets(np.array([0., 1.]), offset)
    expected_curvature = curvature_jet(*jets[1:])
    for spans in (4, 6, 8, 12, 16):
        knots = np.r_[np.zeros(DEGREE), np.linspace(0, 1, spans+1), np.ones(DEGREE)]
        count = len(knots) - DEGREE - 1
        basis = BSpline(knots, np.eye(count), DEGREE)
        fixed = np.r_[0:5, count-5:count]
        free = np.arange(5, count-5)
        boundary = np.concatenate([basis([0., 1.], nu=d)/spans**d for d in range(5)])
        targets = np.concatenate([jets[d]/spans**d for d in range(5)])
        poles = np.empty((count, 2))
        poles[fixed] = np.linalg.solve(boundary[:, fixed], targets)
        basis_sample = basis(sample)
        residual = profile.position(sample, offset) - basis_sample[:, fixed] @ poles[fixed]
        poles[free] = np.linalg.lstsq(basis_sample[:, free], residual, rcond=None)[0]
        spline = BSpline(knots, poles, DEGREE)
        distances = np.linalg.norm(spline(check) - reference, axis=1)
        current = [spline([0., 1.], nu=d) for d in range(1, 5)]
        errors = np.abs(curvature_jet(*current) - expected_curvature).max(axis=0)
        sampled_jets = curvature_jet(*(spline(check, nu=d) for d in range(1, 5)))
        min_curvature, min_rate = sampled_jets[:, :2].min(axis=0)
        if (distances.max() <= POINT_TOL_MM / 5 and np.all(errors <= CURVATURE_TOLS / 5)
                and min(min_curvature, min_rate) >= -1e-8):
            return spline, {
                "degree": DEGREE, "spans": spans, "control_count": count,
                "samples": len(check),
                "same_parameter_max_error_mm": float(distances.max()),
                "endpoint_curvature_jet_max_error": errors.tolist(),
                "sampled_min_curvature_per_mm": float(min_curvature),
                "sampled_min_curvature_rate_per_mm2": float(min_rate),
            }
    raise ValueError("The G4 approximation did not reach the geometric and joint tolerances")
