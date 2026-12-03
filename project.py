"""Build, export, and verify the Mac mini and Mac Studio solid collection."""

import argparse
from pathlib import Path
import subprocess
import sys

from print_models.config import ROOT, WORK, json_read


def run_native(engine, work):
    if engine == "rhino":
        script, argument = "rhino/run.ps1", "-InputManifest"
    else:
        script, argument = "solidworks/export.ps1", "-Manifest"
    stem = "rhino" if engine == "rhino" else "sw"
    report = work/f"{stem}-report.json"
    previous = report.stat().st_mtime_ns if report.exists() else None
    result = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(ROOT/"print_models"/script),
                    argument, str(work/f"{stem}-input.json"),
                    "-Report", str(report)], cwd=ROOT, check=False)
    if engine == "solidworks" and report.exists() and report.stat().st_mtime_ns != previous:
        evidence = json_read(report)
        if not evidence.get("incomplete") and any(row.get("pending_occt_check") for row in evidence["models"]):
            subprocess.run([sys.executable,"-B","-m","print_models.sw_readback","--work",str(work)],
                           cwd=ROOT,check=True)
            return
    result.check_returncode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("build", "rhino", "solidworks", "publish", "verify", "all"))
    parser.add_argument("--work", type=Path, default=WORK)
    args = parser.parse_args()
    work = args.work.resolve()
    if args.command in ("build", "all"):
        subprocess.run([sys.executable,"-B","-m","print_models.build","--work",str(work)],cwd=ROOT,check=True)
    if args.command in ("rhino", "all"):
        run_native("rhino",work)
    if args.command in ("solidworks", "all"):
        run_native("solidworks",work)
    if args.command in ("publish", "verify", "all"):
        from print_models.release import publish, verify
        if args.command == "verify":
            verify()
        else:
            publish(work)


if __name__=="__main__":
    main()
