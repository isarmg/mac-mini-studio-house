"""Pack and verify release assets without adding CAD binaries to Git."""

import argparse
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile

from .config import FORMATS, ROOT, json_write, release_models, sha
from .release import verify as verify_delivery


CAD_ARCHIVES = {"mac-mini": "Mac-mini-CAD.zip", "mac-studio": "Mac-Studio-CAD.zip"}
TECHNICAL = "Technical-Documentation.zip"
VISUALS = "Comparison-PNGs.zip"
MANIFEST = "release-manifest.json"
TECHNICAL_FILES = (
    "README.md", "VERSION", "data/delivery-validation.json",
    *(f"docs/profiles/{m}-{f}.md" for m in CAD_ARCHIVES for f in ("g4", "bezier7")),
    *(f"data/profile-definitions/{m}-{f}.json" for m in CAD_ARCHIVES for f in ("g4", "bezier7")),
    "docs/references/zhihu-rounded-rectangle-1.md", "docs/references/zhihu-rounded-rectangle-2.md",
)
CURRENT_FIGURES = (
    "bezier7-g4-correction/Mac-mini-Studio-Bezier7-G4-comparison-8K.png",
    "Mac-Studio-G4-45deg-yellow-green-8K.png",
)
EARLIER_FIGURES = (
    "Mac-mini-2-Mac-Studio-3-selected-G4-8K.png",
    "Mac-mini-G3-G4-comparison-8K.png",
    "Mac-mini-G4-two-close-variants-8K.png",
    "Mac-mini-Studio-G4-Bezier-curvature-combs-8K.png",
    "Mac-mini-Studio-six-G4-comparison-8K.png",
    "studio-8k/Mac-Studio-G4-article-8K.png",
    "studio-8k/Mac-Studio-G4-no-arc-8K.png",
    "studio-8k/Mac-Studio-G4-refit-8K.png",
    "studio-8k/Mac-Studio-G4-side-by-side-8K.png",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def entries():
    archives = {name: {} for name in CAD_ARCHIVES.values()}
    for _, relative, _, _ in release_models():
        archive = archives[CAD_ARCHIVES[relative.parts[0]]]
        for suffix in FORMATS:
            name = relative.with_suffix(suffix).as_posix()
            archive[name] = ROOT / "deliverables" / name
    archives[TECHNICAL] = {name: ROOT / name for name in TECHNICAL_FILES}
    archives[VISUALS] = {}
    for folder, source, images in (
        ("current", ROOT / "results", CURRENT_FIGURES),
        ("earlier-comparisons", ROOT / ".tmp/g4-corner-comparison", EARLIER_FIGURES),
    ):
        for image in images:
            archives[VISUALS][f"{folder}/{Path(image).name}"] = source / image
    return archives


def version():
    return (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def pack(directory, commit):
    verify_delivery()
    require(
        not subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT).strip(),
        "Commit the release source before packaging its results",
    )
    directory.mkdir(parents=True, exist_ok=True)
    assets = {}
    for name, files in entries().items():
        path = directory / name
        pending = path.with_suffix(".pending.zip")
        with zipfile.ZipFile(pending, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for relative, file in sorted(files.items()):
                archive.write(file, relative)
        pending.replace(path)
        assets[name] = {"sha256": sha(path), "bytes": path.stat().st_size, "files": len(files)}
    json_write(directory / MANIFEST, {"tag": f"v{version()}", "commit": commit, "assets": assets})
    verify(directory, commit)


def verify(directory, commit):
    expected = entries()
    manifest = json.loads((directory / MANIFEST).read_bytes())
    require(manifest["tag"] == f"v{version()}" and manifest["commit"] == commit, "Wrong release tag or commit")
    require(set(manifest["assets"]) == set(expected), "Wrong release asset list")
    require({p.name for p in directory.iterdir()} == {*expected, MANIFEST}, "Missing or extra asset")
    with ExitStack() as stack:
        archives = {}
        for name, files in expected.items():
            path = directory / name
            note = manifest["assets"][name]
            require(note == {"sha256": sha(path), "bytes": path.stat().st_size, "files": len(files)},
                    f"Asset size or checksum differs: {name}")
            archive = stack.enter_context(zipfile.ZipFile(path))
            require(sorted(archive.namelist()) == sorted(files) and archive.testzip() is None,
                    f"Invalid archive or entry list: {name}")
            archives[name] = archive

        technical = archives[TECHNICAL]
        report = json.loads(technical.read("data/delivery-validation.json"))
        require(report["passed"] and report["release"] == version() and report["cad_file_count"] == 48,
                "Wrong CAD acceptance report")
        for relative in TECHNICAL_FILES:
            if relative == "data/delivery-validation.json":
                continue
            if relative.startswith("data/profile-definitions/"):
                require(
                    hashlib.sha256(technical.read(relative)).hexdigest()
                    == report["profile_definition_sha256"][Path(relative).name],
                    f"Profile does not match its acceptance record: {relative}",
                )
            else:
                # Windows and Linux checkouts may use different line endings.
                released = technical.read(relative).replace(b"\r\n", b"\n")
                source = (ROOT / relative).read_bytes().replace(b"\r\n", b"\n")
                require(released == source, f"Release document differs from its source: {relative}")
        for model_id, relative, dimensions, wall in release_models():
            row = report["models"][model_id]
            step = row["step"]
            require(
                step["nominal_dimensions_mm"] == dimensions and step["wall_mm"] == wall
                and step["step_readback"]["passed"] and row["rhino"]["passed"]
                and row["solidworks"]["passed"] and row["solidworks"]["reopened_without_source_copy"],
                f"CAD acceptance evidence missing: {model_id}",
            )
            archive = archives[CAD_ARCHIVES[relative.parts[0]]]
            for suffix in FORMATS:
                name = relative.with_suffix(suffix).as_posix()
                require(hashlib.sha256(archive.read(name)).hexdigest() == row["files_sha256"][suffix],
                        f"CAD file differs from accepted digest: {name}")
    print(f"Verified {len(expected)} ZIP archives and 48 accepted CAD files for v{version()}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("pack", "verify", "names"))
    parser.add_argument("--directory", type=Path, default=ROOT / "results/release-assets")
    configuration = parser.parse_args()
    if configuration.command == "names":
        print(*entries(), MANIFEST, sep="\n")
        return
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if configuration.command == "pack":
        pack(configuration.directory, commit)
    else:
        verify(configuration.directory, commit)


if __name__ == "__main__":
    main()
