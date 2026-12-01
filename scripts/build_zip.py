"""Build a source-only archive accepted by AstrBot's plugin installer."""
import argparse
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = "astrbot_plugin_persona_evolution"


def build(output_dir: Path) -> Path:
    metadata = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
    version = re.search(r"^version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$", metadata, re.MULTILINE)
    if version is None:
        raise ValueError("metadata.yaml lacks a semantic version")
    output_dir.mkdir(parents=True, exist_ok=True)
    archive = output_dir / f"{PLUGIN}-{version[1]}.zip"
    paths = [path for path in ROOT.iterdir() if path.is_file() and path.suffix in {".py", ".yaml", ".json", ".md"}]
    paths.extend(path for folder in ("evolution", "collectors") for path in (ROOT / folder).glob("*.py"))
    paths.extend(path for path in (ROOT / "pages").rglob("*") if path.is_file() and path.suffix in {".html", ".js", ".css"})
    with ZipFile(archive, "w", ZIP_DEFLATED) as file:
        for path in sorted(paths):
            file.write(path, f"{PLUGIN}/{path.relative_to(ROOT).as_posix()}")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    print(build(parser.parse_args().output_dir))
