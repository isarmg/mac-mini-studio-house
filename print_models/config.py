"""Release scope and file identities, independent of CAD libraries."""

import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".tmp/printing-build"
DIMENSIONS = {"mac-mini": (127.0, 50.8), "mac-studio": (197.0, 100.0)}
FAMILIES = ("g4", "bezier7")
VARIANTS = {"solid-1mm": (1.0, None), "solid-full": (None, None),
            "shell-2mm": (None, 2.0), "shell-3mm": (None, 3.0)}
FORMATS = (".stp", ".3dm", ".sldprt")


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def json_read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def json_write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".pending.json")
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)+"\n",
                    encoding="utf-8", newline="\n")
    temp.replace(path)


def release_models():
    for model,(width, full_height) in DIMENSIONS.items():
        for family in FAMILIES:
            for variant,(height, wall) in VARIANTS.items():
                model_id = f"{model}-{family}-{variant}"
                relative = Path(model)/family/variant/model_id
                yield model_id, relative, [width,width,full_height if height is None else height], wall
