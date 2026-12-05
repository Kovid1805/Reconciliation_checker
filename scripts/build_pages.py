"""Build a self-contained static GitHub Pages bundle in `site/`."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from generate_sample_data import generate_datasets  # noqa: E402


def build_pages_site(output_dir: Path, sample_rows: int = 5_000) -> Path:
    """Assemble static HTML/CSS/JS + sample CSVs into ``output_dir``."""
    static_src = ROOT / "recon_checker" / "static"
    static_dest = output_dir / "static"
    sample_dest = static_dest / "sample_data"

    if output_dir.exists():
        shutil.rmtree(output_dir)
    sample_dest.mkdir(parents=True, exist_ok=True)

    shutil.copy2(static_src / "index.html", output_dir / "index.html")
    for asset in ("styles.css", "app.js", "recon_browser.js"):
        shutil.copy2(static_src / asset, static_dest / asset)

    shutil.copy2(ROOT / "config.example.yaml", sample_dest / "config.example.yaml")
    generate_datasets(sample_dest, num_rows=sample_rows, seed=42, inject_issues=True)
    generate_datasets(sample_dest, num_rows=sample_rows, seed=42, inject_issues=False)

    # Prevent GitHub Pages Jekyll from ignoring files starting with underscores
    (output_dir / ".nojekyll").write_text("", encoding="utf-8")
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Build static GitHub Pages bundle.")
    parser.add_argument("--output", default="site", help="Output directory (default: site).")
    parser.add_argument("--rows", type=int, default=5_000, help="Sample rows to bundle.")
    args = parser.parse_args()
    dest = build_pages_site(Path(args.output), sample_rows=args.rows)
    print(f"Built static GitHub Pages bundle at {dest}")


if __name__ == "__main__":
    main()
