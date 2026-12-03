"""Resolve SolidWorks native volume diagnostics with an actual reopened-STEP readback."""

import argparse
from pathlib import Path
import shutil

import cadquery as cq
import numpy as np
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Pnt

from .build import planar_face
from .config import WORK, json_read, json_write, sha


def enforce(ok, message):
    if not ok:
        raise ValueError(message)


def checked_path(path, work):
    p = Path(path).resolve()
    enforce(p.is_relative_to(work), "Native review path is outside the current work folder")
    return p


def check_step(path, reference):
    reader = cq.importers.importStep(str(path)).val()
    enforce(reader.isValid() and len(reader.Solids())==1,"Native verification STEP is not one valid solid")
    w,depth,h = reference["nominal_dimensions_mm"]
    bbox = reader.BoundingBox()
    actual = [bbox.xmin,bbox.ymin,bbox.zmin,bbox.xmax,bbox.ymax,bbox.zmax]
    expected = [-w/2,-depth/2,0,w/2,depth/2,h]
    bound_error = float(np.max(abs(np.array(actual)-expected)))
    enforce(bound_error<.001,f"Native verification STEP extent differs by {bound_error} mm")
    t = reference["wall_mm"]
    bottom, top = planar_face(reader,0.0), planar_face(reader,h)
    enforce(len(bottom.innerWires())==int(bool(t)) and not top.innerWires(),"Wrong bottom opening or top")
    if t:
        ceiling = planar_face(reader,h-t)
        enforce(not ceiling.innerWires(),"Unexpected opening in the inner ceiling")
    mass = GProp_GProps()
    estimated = BRepGProp.VolumePropertiesGK_s(reader.wrapped,mass,1e-9,True,True)
    volume = mass.Mass()
    relative = abs(volume/reference["volume_mm3"]-1)
    enforce(estimated>=0 and relative<1e-4,f"Reopened native verification STEP volume mismatch: {relative}")
    # Distance is evaluated to the boundary shell and not to volume interiors.
    surface = cq.Compound.makeCompound(reader.Faces())
    samples = reference["reference_samples_mm"]
    subset = samples[::max(1,len(samples)//128)] + samples[-2:]
    max_distance = 0.0
    for coord in subset:
        point = BRepBuilderAPI_MakeVertex(gp_Pnt(*coord)).Vertex()
        distance = BRepExtrema_DistShapeShape(point,surface.wrapped)
        enforce(distance.IsDone(),"Failed to project a reference point onto the imported native boundary")
        max_distance = max(max_distance,distance.Value())
    enforce(max_distance<=.005,f"Native verification STEP boundary distance {max_distance} mm is excessive")
    return {"passed":True,"solid_count":1,"bounds_max_difference_mm":bound_error,
            "bottom_open":bool(t),"volume_mm3":volume,"relative_volume_difference":relative,
            "quadrature_error_estimate":estimated,"boundary_sample_count":len(subset),
            "max_reference_sample_distance_mm":max_distance,"verification_step_sha256":sha(path)}


def review(work):
    path = work/"sw-report.json"
    report = json_read(path)
    require_manifest = json_read(work/"sw-input.json")["models"]
    inputs = {entry["id"]:entry for entry in require_manifest}
    by_id = {row["id"]:row for row in report["models"]}
    enforce(not report.get("incomplete") and len(by_id)==len(report["models"]) and set(by_id)==set(inputs),
            "Native run did not finish its requested inventory")
    for row in report["models"]:
        if not row.get("pending_occt_check"):
            continue
        model = inputs[row["id"]]
        enforce(row["reopened_without_source_copy"] is True and row.get("reopened_geometry"),
                "There is no previous valid native reopen evidence")
        enforce(model["step_sha256"]==row["step_sha256"]==sha(checked_path(model["step"],work)),
                "The associated source STEP changed")
        candidate = checked_path(row["candidate_path"],work)
        verification = checked_path(row["verification_step_path"],work)
        enforce(sha(candidate)==row["output_sha256"] and sha(verification)==row["verification_step_sha256"],
                "Auxiliary native evidence is stale")
        record = check_step(verification,model)
        output = checked_path(model["output"],work)
        if candidate != output:
            pending = output.with_name(output.stem+".accepted.sldprt")
            shutil.copy2(candidate,pending)
            pending.replace(output)
        for key in ("candidate_path","verification_step_path","pending_occt_check"):
            row.pop(key,None)
        row.update(passed=True,occt_reopened_step_verification=record)
        print(f"{row['id']}: native STEP volume and boundary accepted",flush=True)
    report["passed"] = all(row.get("passed") is True for row in report["models"])
    json_write(path,report)
    enforce(report["passed"],"Some SolidWorks models still failed native verification")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work",type=Path,default=WORK)
    args=parser.parse_args()
    review(args.work.resolve())


if __name__=="__main__":
    main()
