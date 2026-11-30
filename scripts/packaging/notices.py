"""Collect interpreter and build-environment notices for distribution."""

from importlib.metadata import distributions
from pathlib import Path
import shutil
import sys


def collect(destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    python_license = Path(sys.base_prefix) / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "LICENSE.txt"
    shutil.copyfile(python_license, destination / "Python-LICENSE.txt")
    for package in distributions():
        label = package.metadata["Name"]
        for entry in package.files or ():
            if entry.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS")):
                source = package.locate_file(entry)
                if source.is_file():
                    shutil.copyfile(source, destination / f"{label}-{entry.name}")
    (destination / "Natural-Earth.txt").write_text(
        "Natural Earth 1:110m country boundaries v5.1.2 (public domain).\n"
        "https://www.naturalearthdata.com/about/terms-of-use/\n", encoding="utf-8",
    )


if __name__ == "__main__":
    collect(Path(sys.argv[1]))
