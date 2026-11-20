"""Make and independently read back the G4 STEP wires and solids."""

from dataclasses import dataclass
import hashlib

import cadquery as cq
import numpy as np
from scipy.interpolate import BSpline
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.Geom import Geom_BSplineCurve
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.gp import gp_Pnt

from .profile import CURVATURE_TOLS, G4Profile, POINT_TOL_MM, TANGENT_TOL, curvature_jet


DIMENSION_TOL_MM = 1e-4
ROTATIONS = (
    np.eye(2), np.array([[0, -1], [1, 0]]), -np.eye(2), np.array([[0, 1], [-1, 0]]),
)


def spline_edge(poles, knots, degree, z):
    locations = TColgp_Array1OfPnt(1, len(poles))
    for i, (x, y) in enumerate(poles, 1):
        locations.SetValue(i, gp_Pnt(float(x), float(y), z))
    distinct, counts = np.unique(knots, return_counts=True)
    values = TColStd_Array1OfReal(1, len(distinct))
    multiplicities = TColStd_Array1OfInteger(1, len(counts))
    for i, (knot, count) in enumerate(zip(distinct, counts), 1):
        values.SetValue(i, float(knot))
        multiplicities.SetValue(i, int(count))
    curve = Geom_BSplineCurve(locations, values, multiplicities, degree)
    return cq.Edge(BRepBuilderAPI_MakeEdge(curve).Edge())


@dataclass
class Boundary:
    profile: G4Profile
    spline: BSpline
    offset: float = 0.0

    def edges(self, z):
        poles = self.spline.c
        knots = self.spline.t
        opposite = poles[::-1, ::-1]
        arc_points = self.profile.arc(
            np.array([self.profile.join_angle, np.pi/4, np.pi/2-self.profile.join_angle]),
            self.offset,
        )
        edges = []
        for i, rotation in enumerate(ROTATIONS):
            edges.append(spline_edge(poles @ rotation, knots, self.spline.k, z))
            if self.profile.arc_fraction > 1e-10:
                points = [cq.Vector(float(x), float(y), z) for x, y in arc_points @ rotation]
                edges.append(cq.Edge.makeThreePointArc(*points))
            edges.append(spline_edge(opposite @ rotation, 1-knots[::-1], self.spline.k, z))
            end = opposite[-1] @ rotation
            start = poles[0] @ ROTATIONS[(i+1) % 4]
            edges.append(cq.Edge.makeLine(cq.Vector(*end, z), cq.Vector(*start, z)))
        return edges

    def wire(self, z):
        wire = cq.Wire.assembleEdges(self.edges(z))
        if not wire.IsClosed() or not wire.isValid():
            raise ValueError("The G4 profile is not a valid closed CAD wire")
        return wire


def curve_point(adaptor, fraction):
    low, high = adaptor.FirstParameter(), adaptor.LastParameter()
    return np.array(adaptor.Value(low + (high-low)*fraction).Coord())


def joint_state(adaptor, reverse, at_end):
    at_high = at_end != reverse
    u = adaptor.LastParameter() if at_high else adaptor.FirstParameter()
    derivatives = [
        np.array(adaptor.DN(u, order).Coord()[:2]) * (-1 if reverse and order % 2 else 1)
        for order in range(1, 5)
    ]
    tangent = derivatives[0] / np.linalg.norm(derivatives[0])
    return tangent, curvature_jet(*derivatives)


def verify_wire(boundary, actual_wire, z):
    if not actual_wire.IsClosed():
        raise ValueError("An exported profile wire is open")
    expected = boundary.edges(z)
    remaining = [(edge.geomType(), BRepAdaptor_Curve(edge.wrapped))
                 for edge in actual_wire.Edges()]
    if len(remaining) != len(expected):
        raise ValueError("An exported profile has the wrong edge count")
    ordered = []
    max_point = 0.0
    check_parameters = np.linspace(0, 1, 129)
    for edge in expected:
        target = BRepAdaptor_Curve(edge.wrapped)
        start, end = curve_point(target, 0), curve_point(target, 1)
        for i, (kind, curve) in enumerate(remaining):
            if kind != edge.geomType():
                continue
            a, b = curve_point(curve, 0), curve_point(curve, 1)
            same = max(np.linalg.norm(start-a), np.linalg.norm(end-b))
            reversed_distance = max(np.linalg.norm(start-b), np.linalg.norm(end-a))
            if min(same, reversed_distance) <= POINT_TOL_MM:
                reverse = reversed_distance < same
                remaining.pop(i)
                ordered.append((curve, reverse))
                break
        else:
            raise ValueError(f"Missing exported {edge.geomType()} profile edge")
        for t in check_parameters:
            max_point = max(max_point, float(np.linalg.norm(
                curve_point(target, t) - curve_point(curve, 1-t if reverse else t)
            )))

    max_gap, max_tangent = 0.0, 0.0
    jet_error = np.zeros(3)
    for (left, left_reverse), (right, right_reverse) in zip(ordered, ordered[1:] + ordered[:1]):
        left_end = curve_point(left, 0 if left_reverse else 1)
        right_start = curve_point(right, 1 if right_reverse else 0)
        max_gap = max(max_gap, float(np.linalg.norm(left_end - right_start)))
        t1, k1 = joint_state(left, left_reverse, True)
        t2, k2 = joint_state(right, right_reverse, False)
        max_tangent = max(max_tangent, float(np.linalg.norm(t1-t2)))
        jet_error = np.maximum(jet_error, np.abs(k1-k2))
    if (max(max_gap, max_point) > POINT_TOL_MM or max_tangent > TANGENT_TOL
            or np.any(jet_error > CURVATURE_TOLS)):
        raise ValueError(
            f"Profile readback failed: point={max_point}, gap={max_gap}, "
            f"tangent={max_tangent}, curvature jet={jet_error}"
        )
    return {
        "edge_count": len(ordered), "comparison_samples_per_edge": len(check_parameters),
        "max_step_difference_mm": max_point, "max_joint_gap_mm": max_gap,
        "max_tangent_vector_difference": max_tangent,
        "max_curvature_jump_per_mm": float(jet_error[0]),
        "max_curvature_s_jump_per_mm2": float(jet_error[1]),
        "max_curvature_ss_jump_per_mm3": float(jet_error[2]),
    }


def write_step(shape, path):
    cq.exporters.export(shape, str(path), exportType="STEP")
    reader = cq.importers.importStep(str(path)).val()
    if not reader.isValid():
        raise ValueError(f"Invalid STEP readback: {path.name}")
    with path.open("rb") as stream:
        sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    return reader, {"file": path.name, "sha256": sha256}


def export_profile(boundary, path):
    # A face retains its ordered boundary when STEP readers unpack free curve sets.
    face = cq.Face.makeFromWires(boundary.wire(0.0))
    reader, record = write_step(face, path)
    if len(reader.Faces()) != 1 or reader.Solids():
        raise ValueError("Expected one planar STEP reference face")
    record["profile_readback"] = verify_wire(boundary, planar_face(reader, 0.0).outerWire(), 0.0)
    return record


def planar_face(shape, z):
    faces = []
    for face in shape.Faces():
        box = face.BoundingBox()
        if face.geomType() == "PLANE" and max(abs(box.zmin-z), abs(box.zmax-z)) < DIMENSION_TOL_MM:
            faces.append(face)
    if len(faces) != 1:
        raise ValueError(f"Expected one planar face at Z={z:g}, found {len(faces)}")
    return faces[0]


def export_solid(outer, height, cavity, path):
    shape = cq.Solid.extrudeLinear(outer.wire(0.0), [], (0, 0, height))
    inner_z = None
    if cavity is not None:
        inner_z = height - cavity.offset
        # Put the cutter rim on the datum so the boolean reuses its exact edge curves.
        cutter = cq.Solid.extrudeLinear(cavity.wire(0.0), [], (0, 0, inner_z))
        shape = shape.cut(cutter, tol=1e-7)
    if not shape.isValid() or len(shape.Solids()) != 1:
        raise ValueError("Extrusion or cavity cut failed")
    reader, record = write_step(shape, path)
    box = reader.BoundingBox()
    nominal_width = outer.profile.half_width * 2
    actual = np.array([box.xlen, box.ylen, box.zlen])
    expected = np.array([nominal_width, nominal_width, height])
    centers = [(box.xmin+box.xmax)/2, (box.ymin+box.ymax)/2, box.zmin]
    if max(abs(actual-expected).max(), max(map(abs, centers))) > DIMENSION_TOL_MM:
        raise ValueError(f"STEP dimensions or datum changed: {actual}, {centers}")
    if len(reader.Solids()) != 1 or reader.Volume() <= 0:
        raise ValueError("Expected one positive-volume STEP solid")
    top, bottom = planar_face(reader, height), planar_face(reader, 0.0)
    if top.innerWires() or len(bottom.innerWires()) != int(cavity is not None):
        raise ValueError("Unexpected topology of flat cap or bottom opening")
    record.update({
        "nominal_dimensions_mm": expected.tolist(), "readback_dimensions_mm": actual.tolist(),
        "wall_and_top_thickness_mm": None if cavity is None else cavity.offset,
        "readback": {
            "kernel": "Open CASCADE", "solid_count": 1, "faces": len(reader.Faces()),
            "outer_top": verify_wire(outer, top.outerWire(), height),
            "outer_bottom": verify_wire(outer, bottom.outerWire(), 0.0),
        },
    })
    if cavity is not None:
        record["readback"]["inner_bottom"] = verify_wire(cavity, bottom.innerWires()[0], 0.0)
        ceiling = planar_face(reader, inner_z)
        record["readback"]["inner_ceiling"] = verify_wire(cavity, ceiling.outerWire(), inner_z)
    return record
