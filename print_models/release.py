"""Check source-bound readback evidence and publish the 48 requested CAD files."""

import argparse
from pathlib import Path
import re
import shutil

from .config import FAMILIES, DIMENSIONS, FORMATS, ROOT, WORK, json_read, json_write, release_models, sha


DELIVERY = ROOT / "deliverables"
DOCUMENTS = ROOT / "docs/profiles"
DEFINITIONS = ROOT / "data/profile-definitions"
REPORT = ROOT / "data/delivery-validation.json"
VERSION = ROOT / "VERSION"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def promised_entries(directory):
    return {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()}


def verify_documents():
    expected = {f"{model}-{family}.md" for model in DIMENSIONS for family in FAMILIES}
    require(promised_entries(DOCUMENTS) == expected, "Expected exactly four mathematical documents")
    for name in sorted(expected):
        path = DOCUMENTS/name
        body = path.read_text(encoding="utf-8")
        for link in re.findall(r"\]\(([^)]+)\)",body):
            local = link.split("#",1)[0]
            if local and "://" not in local:
                require((path.parent/local).exists(),f"Broken link in {name}: {link}")


def native_report(path, expected):
    report = json_read(path)
    require(report.get("passed") is True and not report.get("incomplete"), f"Not accepted: {path.name}")
    rows = report["models"]
    by_id = {item["id"]:item for item in rows}
    require(len(by_id)==len(rows) and set(by_id)==expected,f"Wrong model inventory in {path.name}")
    return by_id


def bound_file(path, digest):
    return bool(digest) and path.is_file() and path.stat().st_size>0 and sha(path)==digest


def release_profiles(directory):
    profiles = {}
    for model in DIMENSIONS:
        for family in FAMILIES:
            name = f"{model}-{family}.json"
            data = json_read(directory/name)
            require(data["model"] == model and data["family"] == family, "Profile identity differs")
            require(set(data["profiles"]) == {"0mm", "2mm", "3mm"}, f"Wrong offsets in {name}")
            if family == "bezier7":
                for offset, profile in data["profiles"].items():
                    split = profile.get("bezier_decomposition", {})
                    require(
                        profile.get("source_family") == "g4"
                        and split.get("spans_per_half_corner") == 8
                        and len(profile["segments"]) == 68
                        and sum(segment["degree"] == 1 for segment in profile["segments"]) == 4
                        and all(
                            segment["degree"] == 7 and len(segment["poles_mm"]) == 8
                            and segment["knots"] == [0.0]*8 + [1.0]*8
                            for segment in profile["segments"] if segment["degree"] != 1
                        ),
                        f"Expected the corrected G4 Bézier decomposition in {name}, {offset}",
                    )
            profiles[name] = data
    return profiles


def publish(work):
    catalog = list(release_models())
    expected = {i[0] for i in catalog}
    step = json_read(work/"step-validation.json")["models"]
    require(set(step)==expected,"STEP report must cover all 16 geometries")
    rhino = native_report(work/"rhino-report.json",expected)
    sw = native_report(work/"sw-report.json",expected)
    profiles = release_profiles(work/"profile-definitions")
    verify_documents()
    source_dir = work/"artifacts"
    records = {}
    for model_id,rel,nominal,wall in catalog:
        original = step[model_id]
        require(original["relative"]==rel.as_posix() and original["nominal_dimensions_mm"]==nominal
                and original["wall_mm"]==wall and original["step_readback"]["passed"] is True,
                f"STEP scope or readback differs: {model_id}")
        require(
            all(check["verified_continuity"] == "G4" for check in original["step_readback"]["contours"].values()),
            f"STEP G4 contour validation missing: {model_id}",
        )
        step_sha = original["step_sha256"]
        digests = {".stp":step_sha}
        for engine,item,suffix in (("Rhino",rhino[model_id],".3dm"),("SolidWorks",sw[model_id],".sldprt")):
            require(item["passed"] is True and item["step_sha256"]==step_sha,
                    f"{engine} report is stale or did not pass: {model_id}")
            digests[suffix] = item["output_sha256"]
        for suffix,digest in digests.items():
            require(bound_file((source_dir/rel).with_suffix(suffix),digest),f"Missing or altered: {rel}{suffix}")
        # The native log records an absolute build path for diagnostics. The
        # repository publishes only the portable path and its file digest.
        published_rhino = {key:value for key,value in rhino[model_id].items() if key != "output"}
        records[model_id] = {"step":original,"rhino":published_rhino,"solidworks":sw[model_id],
                             "files_sha256":digests}
    expected_files = {rel.with_suffix(ext).as_posix() for _,rel,_,_ in catalog for ext in FORMATS}
    require(promised_entries(DELIVERY)<=expected_files,"Unexpected files in deliverables; publication left them intact")
    for _,rel,_,_ in catalog:
        for ext in FORMATS:
            destination = (DELIVERY/rel).with_suffix(ext)
            destination.parent.mkdir(parents=True,exist_ok=True)
            staged = work/"publish-files"/rel.with_suffix(ext)
            staged.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2((source_dir/rel).with_suffix(ext),staged)
            staged.replace(destination)
    definitions = {}
    for name, data in profiles.items():
        json_write(DEFINITIONS/name,data)
        definitions[name]=sha(DEFINITIONS/name)
    json_write(REPORT,{"schema_version":1,"release":VERSION.read_text(encoding="utf-8").strip(),
                      "passed":True,"units":"mm","geometry_count":16,
                      "cad_file_count":48,"mathematical_document_count":4,
                      "profile_definition_sha256":definitions,"models":records})
    verify()


def verify():
    report = json_read(REPORT)
    require(report["passed"] is True and report["cad_file_count"]==48 and report["geometry_count"]==16,
            "Delivery was not accepted")
    require(report.get("release") == VERSION.read_text(encoding="utf-8").strip(),
            "The published CAD files belong to a different release")
    expected_files = set()
    for model_id,rel,nominal,wall in release_models():
        row = report["models"][model_id]
        require(row["step"]["nominal_dimensions_mm"]==nominal and row["step"]["wall_mm"]==wall,
                f"Dimensions or wall differ: {model_id}")
        for ext in FORMATS:
            path = rel.with_suffix(ext)
            expected_files.add(path.as_posix())
            require(bound_file(DELIVERY/path,row["files_sha256"][ext]),f"File differs from accepted digest: {path}")
    require(promised_entries(DELIVERY)==expected_files,"Deliverables contains missing or extra files")
    names = {f"{model}-{family}.json" for model in DIMENSIONS for family in FAMILIES}
    require(set(report["profile_definition_sha256"])==names and promised_entries(DEFINITIONS)==names,
            "Release must contain the four accepted profile definitions")
    for name,digest in report["profile_definition_sha256"].items():
        require(bound_file(DEFINITIONS/name,digest),f"Profile definition altered: {name}")
    release_profiles(DEFINITIONS)
    verify_documents()
    print("PASS: 16 geometries, 48 CAD files and four mathematical documents")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("verify","publish"))
    parser.add_argument("--work",type=Path,default=WORK)
    args=parser.parse_args()
    if args.command=="publish":
        publish(args.work.resolve())
    else:
        verify()


if __name__=="__main__":
    main()
