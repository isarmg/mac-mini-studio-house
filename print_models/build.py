"""Construct and verify STEP solids, then write native-export input manifests."""

import argparse
from pathlib import Path

import cadquery as cq
import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.Geom import Geom_BSplineCurve
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.gp import gp_Pnt

from .g4_math import curvature_jet
from .config import DIMENSIONS, FAMILIES, VARIANTS, WORK, json_write, sha
from .profiles import boundary


GEOMETRY_TOL = 1e-5


def cad_edge(segment, z):
    if segment.degree == 1:
        return cq.Edge.makeLine(*(cq.Vector(float(x), float(y), z) for x,y in segment.points))
    poles = TColgp_Array1OfPnt(1, len(segment.points))
    distinct, counts = np.unique(segment.knots, return_counts=True)
    knots = TColStd_Array1OfReal(1, len(distinct))
    multiplicities = TColStd_Array1OfInteger(1, len(distinct))
    for i, (x,y) in enumerate(segment.points, 1):
        poles.SetValue(i, gp_Pnt(float(x), float(y), z))
    for i, (k,m) in enumerate(zip(distinct, counts), 1):
        knots.SetValue(i, float(k))
        multiplicities.SetValue(i, int(m))
    spline = Geom_BSplineCurve(poles, knots, multiplicities, segment.degree)
    return cq.Edge(BRepBuilderAPI_MakeEdge(spline).Edge())


def wire(segments, z):
    profile = cq.Wire.assembleEdges([cad_edge(segment, z) for segment in segments])
    if not profile.IsClosed() or not profile.isValid():
        raise ValueError("Invalid planar profile wire")
    return profile


def planar_face(shape, z):
    matches = []
    for face in shape.Faces():
        box = face.BoundingBox()
        if face.geomType() == "PLANE" and max(abs(box.zmin-z), abs(box.zmax-z)) < GEOMETRY_TOL:
            matches.append(face)
    if len(matches) != 1:
        raise ValueError(f"Expected one face at Z={z}; found {len(matches)}")
    return matches[0]


def value(adapter, t):
    u = adapter.FirstParameter() + (adapter.LastParameter()-adapter.FirstParameter())*t
    return np.array(adapter.Value(u).Coord())


def joint(adapter, reversed_order, end):
    u = adapter.LastParameter() if end != reversed_order else adapter.FirstParameter()
    derivatives = [np.array(adapter.DN(u, i).Coord()[:2])*(-1 if reversed_order and i%2 else 1)
                   for i in range(1, 5)]
    return derivatives[0]/np.linalg.norm(derivatives[0]), curvature_jet(*derivatives)


def verify_wire(expected, actual, z, continuity):
    remaining = [BRepAdaptor_Curve(edge.wrapped) for edge in actual.Edges()]
    if not actual.IsClosed() or len(remaining) != len(expected):
        raise ValueError("STEP contour no longer has its expected closed edge structure")
    sample = np.linspace(0.0, 1.0, 129)
    ordered = []
    max_deviation = 0.0
    for segment in expected:
        points = np.c_[segment.xy(sample), np.full(len(sample), z)]
        for i, adapter in enumerate(remaining):
            start, end = value(adapter, 0), value(adapter, 1)
            forward = max(np.linalg.norm(points[0]-start), np.linalg.norm(points[-1]-end))
            backward = max(np.linalg.norm(points[0]-end), np.linalg.norm(points[-1]-start))
            if min(forward,backward) < GEOMETRY_TOL:
                reverse = backward < forward
                ordered.append((adapter,reverse))
                remaining.pop(i)
                actual_points = np.array([value(adapter, 1-t if reverse else t) for t in sample])
                max_deviation = max(max_deviation, float(np.linalg.norm(actual_points-points,axis=1).max()))
                break
        else:
            raise ValueError("STEP is missing a contour segment")
    deviations = np.zeros(3)
    tangent_error = 0.0
    for (a, ar), (b, br) in zip(ordered, ordered[1:]+ordered[:1]):
        at, ak = joint(a, ar, True)
        bt, bk = joint(b, br, False)
        deviations = np.maximum(deviations, abs(ak-bk))
        tangent_error = max(tangent_error, float(np.linalg.norm(at-bt)))
    if max_deviation > GEOMETRY_TOL or tangent_error > 1e-8 or deviations[:continuity-1].max()>1e-8:
        raise ValueError(f"STEP contour or G{continuity} join failed: {max_deviation}, {tangent_error}, {deviations}")
    return {"curve_difference_mm": max_deviation, "tangent_vector_jump": tangent_error,
            "curvature_arc_derivative_jumps": deviations[:continuity-1].tolist(),
            "samples_per_segment": len(sample), "verified_continuity": f"G{continuity}"}


def sample_surfaces(outside, height, inside, wall):
    samples = []
    t = np.linspace(0,1,9)
    for segments, high in ((outside,height),(inside,height-wall if inside else 0)):
        if segments:
            for segment in segments:
                xy = segment.xy(t)
                for z in (0, high*.43, high):
                    samples.extend(np.c_[xy,np.full(len(t), z)].tolist())
    samples += [[0.0, 0.0, height], [0.0, 0.0, height-wall if inside else 0.0]]
    return samples


def verify_step(shape, outer, inner, width, height, wall, volume, continuity):
    if not shape.isValid() or len(shape.Solids()) != 1:
        raise ValueError("Expected one valid STEP solid")
    bounds = shape.BoundingBox()
    actual = [bounds.xmin,bounds.ymin,bounds.zmin,bounds.xmax,bounds.ymax,bounds.zmax]
    expected = [-width/2,-width/2,0,width/2,width/2,height]
    bound_error = float(np.max(abs(np.array(actual)-expected)))
    if bound_error > GEOMETRY_TOL:
        raise ValueError(f"STEP dimensions differ: {actual}")
    top, bottom = planar_face(shape,height), planar_face(shape,0.0)
    if top.innerWires() or len(bottom.innerWires()) != int(bool(wall)):
        raise ValueError("STEP top and bottom opening do not match the requested type")
    contours = {"outer_top": verify_wire(outer, top.outerWire(), height, continuity),
                "outer_bottom": verify_wire(outer, bottom.outerWire(), 0.0, continuity)}
    if wall:
        roof = planar_face(shape,height-wall)
        if roof.innerWires():
            raise ValueError("Interior ceiling unexpectedly contains holes")
        contours.update({"inner_bottom":verify_wire(inner,bottom.innerWires()[0],0.0,continuity),
                         "inner_ceiling":verify_wire(inner,roof.outerWire(),height-wall,continuity)})
    props = GProp_GProps()
    quadrature_error = BRepGProp.VolumePropertiesGK_s(shape.wrapped,props,1e-9,True,True)
    actual_volume = props.Mass()
    volume_error = abs(actual_volume/volume-1)
    if quadrature_error < 0 or volume_error > 1e-5:
        raise ValueError(f"STEP mass differs from planar Green integration: {actual_volume}, {volume}")
    return {"passed":True,"solid_count":1,"bounds_mm":actual,"bounds_max_difference_mm":bound_error,
            "volume_mm3":actual_volume,"relative_volume_difference":volume_error,
            "volume_quadrature_error_estimate":quadrature_error,"bottom_open":bool(wall),
            "top_plate_thickness_mm":wall,"contours":contours}


def build_one(root, model, family, variant):
    width, full_height = DIMENSIONS[model]
    height, wall = VARIANTS[variant]
    height = full_height if height is None else height
    outer, outside = boundary(model,family)
    inner, inside = boundary(model,family,wall) if wall else (None,None)
    solid = cq.Solid.extrudeLinear(wire(outer,0.0),[],(0,0,height))
    if wall:
        cutter = cq.Solid.extrudeLinear(wire(inner,0.0),[],(0,0,height-wall))
        solid = solid.cut(cutter,tol=1e-7)
    if not solid.isValid() or len(solid.Solids()) != 1:
        raise ValueError("Solid construction failed")
    area = outside["area_mm2"]
    volume = height*area
    if wall:
        area_inner_expected = area-wall*outside["perimeter_mm"]+np.pi*wall**2
        if abs(inside["area_mm2"]-area_inner_expected) > .002:
            raise ValueError("Inner section area does not agree with a constant-distance offset")
        volume -= (height-wall)*inside["area_mm2"]
    model_id = f"{model}-{family}-{variant}"
    relative = Path(model)/family/variant/model_id
    base = root/relative
    base.parent.mkdir(parents=True,exist_ok=True)
    filename = base.with_suffix(".stp")
    pending = filename.with_name(filename.stem+".pending.stp")
    cq.exporters.export(solid,str(pending),exportType="STEP")
    readback = cq.importers.importStep(str(pending)).val()
    evidence = verify_step(readback,outer,inner,width,height,wall,volume,4 if family=="g4" else 3)
    pending.replace(filename)
    print(f"{model_id}: STEP solid passed",flush=True)
    entry = {"id":model_id,"model":model,"family":family,"variant":variant,
             "relative":relative.as_posix(),"step":str(filename),"step_sha256":sha(filename),
             "nominal_dimensions_mm":[width,width,height],"wall_mm":wall,"volume_mm3":volume,
             "reference_samples_mm":sample_surfaces(outer,height,inner,wall)}
    rhino = {**entry,"output":str(base.with_suffix(".3dm")),"outer_segments":outside["segments"],
             "inner_segments":inside["segments"] if inside else []}
    sw = {**entry,"output":str(base.with_suffix(".sldprt"))}
    return entry, rhino, sw, evidence


def build_all(stage, work, models):
    step, rhino, sw = {}, [], []
    profiles = work/"profile-definitions"
    for model in models:
        for family in FAMILIES:
            for variant in VARIANTS:
                entry,rhino_entry,sw_entry,evidence = build_one(stage,model,family,variant)
                info = {key:value for key,value in entry.items() if key not in ("reference_samples_mm","step")}
                step[entry["id"]] = {**info,"step_readback":evidence}
                rhino.append(rhino_entry)
                sw.append(sw_entry)
            notes = {f"{int(t)}mm":boundary(model,family,t)[1] for t in (0.,2.,3.)}
            json_write(profiles/f"{model}-{family}.json", {"model":model,"family":family,"units":"mm","profiles":notes})
    json_write(work/"step-validation.json", {"schema_version":1,"models":step})
    json_write(work/"rhino-input.json", {"schema_version":1,"models":rhino})
    json_write(work/"sw-input.json", {"schema_version":1,"models":sw})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work",type=Path,default=WORK)
    parser.add_argument("--model",choices=[*DIMENSIONS,"both"],default="both")
    args=parser.parse_args()
    work=args.work.resolve()
    build_all(work/"artifacts",work,DIMENSIONS if args.model=="both" else [args.model])


if __name__=="__main__":
    main()
