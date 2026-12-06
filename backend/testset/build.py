"""Build the location test set: download sources, write images and manifest.jsonl.

    python -m testset.build [--dir /testdata] [--groups satellite-ortho,drone-real,...]

Groups: satellite-rpc (WorldView-3, ~6 GB download, cached), satellite-ortho (Sentinel-2),
drone-real (OpenDroneMap photos with GCPs), drone-synthetic (rendered from OpenAerialMap).
Downloads are cached under <dir>/cache. Rebuilding a group replaces its folder <dir>/<group> and
its manifest entries; the manifest is saved after each group, so a failing group loses only itself.
"""

from __future__ import annotations

import argparse
import logging
import shutil
import time
from collections.abc import Callable
from pathlib import Path

from testset import drone_real, drone_synthetic, satellite_ortho, satellite_rpc
from testset.manifest import DEFAULT_DIR, Item, merge, save

LOG = logging.getLogger("testset.build")

BUILDERS: dict[str, Callable[[Path, Path], list[Item]]] = {
    "satellite-rpc": satellite_rpc.build,
    "satellite-ortho": satellite_ortho.build,
    "drone-real": drone_real.build,
    "drone-synthetic": drone_synthetic.build,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--groups", default=",".join(BUILDERS), help="comma-separated (default: all)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    groups = [g for g in args.groups.split(",") if g]
    unknown = set(groups) - set(BUILDERS)
    if unknown:
        parser.error(f"unknown groups: {', '.join(sorted(unknown))}")
    args.dir.mkdir(parents=True, exist_ok=True)
    total = 0
    for group in groups:
        started = time.monotonic()
        shutil.rmtree(args.dir / group, ignore_errors=True)  # no stale crops from an earlier build
        items = BUILDERS[group](args.dir, args.dir / "cache")
        path = save(merge(args.dir, items, {group}), args.dir)
        LOG.info("%s: %d items in %.0f s", group, len(items), time.monotonic() - started)
        total += len(items)
    print(f"{total} items written; manifest: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
