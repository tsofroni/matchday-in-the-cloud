"""Build the commentary Lambda's layer without Docker: `python -m infra.build_layers`.

pip downloads Linux arm64 wheels for Python 3.13 (the Lambda runtime and architecture) into
build/layers/commentary/python, whatever the machine it runs on. Packages the runtime already
has (boto3, botocore and their helpers) are removed, which keeps the layer small and the
runtime's own, tested versions in charge.

A stamp file holds the hash of requirements-commentary.txt, so a second run with unchanged
requirements does nothing. `make synth`, `make diff` and `make core-up` call this first.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = REPO_ROOT / "requirements-commentary.txt"
LAYER_DIR = REPO_ROOT / "build" / "layers" / "commentary"
STAMP = LAYER_DIR / ".requirements-sha256"

# In the Lambda Python runtime already; a second copy in the layer would shadow it.
RUNTIME_PACKAGES = ("boto3", "botocore", "s3transfer", "jmespath", "dateutil", "urllib3", "six")
PIP_PLATFORM_ARGS = [
    "--platform",
    "manylinux2014_aarch64",
    "--implementation",
    "cp",
    "--python-version",
    "3.13",
    "--only-binary=:all:",
]


def requirements_hash() -> str:
    return hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()


def prune(site: Path) -> None:
    for entry in site.iterdir():
        name = entry.name.lower()
        base = name.split("-")[0]
        if base in RUNTIME_PACKAGES or name.startswith("python_dateutil") or name == "bin":
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
    for cache in site.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)


def build(force: bool = False) -> Path:
    if not force and STAMP.exists() and STAMP.read_text() == requirements_hash():
        print(f"Layer is up to date: {LAYER_DIR.relative_to(REPO_ROOT)}")
        return LAYER_DIR
    if LAYER_DIR.exists():
        shutil.rmtree(LAYER_DIR)
    site = LAYER_DIR / "python"
    site.mkdir(parents=True)
    print("Building the commentary layer (Linux arm64, Python 3.13) ...")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--quiet",
            "--disable-pip-version-check",
            *PIP_PLATFORM_ARGS,
            "--target",
            str(site),
            "-r",
            str(REQUIREMENTS),
        ],
        check=True,
    )
    prune(site)
    STAMP.write_text(requirements_hash())
    size = sum(f.stat().st_size for f in site.rglob("*") if f.is_file()) / 1e6
    print(f"Layer ready: {LAYER_DIR.relative_to(REPO_ROOT)} ({size:.0f} MB unzipped)")
    return LAYER_DIR


if __name__ == "__main__":
    build(force="--force" in sys.argv)
