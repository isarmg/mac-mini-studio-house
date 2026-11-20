"""Regress curvature derivatives, inward offsets and zero-arc STEP joints."""

from pathlib import Path
import tempfile
import unittest

import numpy as np

from .cad import Boundary, export_profile, export_solid
from .profile import G4Profile, curvature_jet, transition_spline


class G4GeometryTests(unittest.TestCase):
    def test_analytic_inward_offset_curvature_derivatives(self):
        profile = G4Profile(63.5, 22.237, 0.085)
        u = np.linspace(0, 1, 33)
        offset = 3.0
        length, radius = profile.transition_length, profile.radius
        k = (10*u**3 - 15*u**4 + 6*u**5) / radius
        k_s = 30*u**2*(1-u)**2 / (radius*length)
        k_ss = 60*u*(1-u)*(1-2*u) / (radius*length**2)
        speed = 1 - offset*k
        expected = np.c_[
            k/speed, k_s/speed**3, k_ss/speed**4 + 3*offset*k_s**2/speed**5,
        ]
        np.testing.assert_allclose(
            curvature_jet(*profile.jets(u, offset)[1:]), expected, atol=1e-13, rtol=0
        )

    def test_mirrored_transitions_keep_g4_after_step_readback(self):
        profile = G4Profile(98.5, 26.464, 0.0)
        offset = 2.0
        spline, approximated = transition_spline(profile, offset)
        with tempfile.TemporaryDirectory() as folder:
            record = export_profile(Boundary(profile, spline, offset), Path(folder) / "ref.stp")
        checked = record["profile_readback"]
        self.assertEqual(checked["edge_count"], 12)
        self.assertLess(checked["max_curvature_ss_jump_per_mm3"], 1e-8)
        self.assertLess(approximated["same_parameter_max_error_mm"], 2e-6)

    def test_cavity_cut_preserves_the_g4_rim(self):
        profile = G4Profile(63.5, 22.237, 0.085)
        outer = Boundary(profile, transition_spline(profile, 0.0)[0])
        inner = Boundary(profile, transition_spline(profile, 3.0)[0], 3.0)
        with tempfile.TemporaryDirectory() as folder:
            record = export_solid(outer, 50.0, inner, Path(folder) / "shell.stp")
        for edge_set in ("inner_bottom", "inner_ceiling"):
            readback = record["readback"][edge_set]
            self.assertLess(readback["max_curvature_ss_jump_per_mm3"], 1e-8)
            self.assertLess(readback["max_step_difference_mm"], 1e-5)


if __name__ == "__main__":
    unittest.main()
