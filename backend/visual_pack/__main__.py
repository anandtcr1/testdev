"""Reference packs for the visual step (docs/VISUAL.md).

Build (on a machine with internet access), then copy the pack folder to the server:

    python -m visual_pack build --out /refdata/kerala --area bbox:74.8,8.2,77.5,12.8
    python -m visual_pack build --out /refdata/sites --area point:7.749,46.02,40 --area areas.geojson
    python -m visual_pack check /refdata/kerala      # sizes and checksums against the manifest
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from visual_pack import areas as areas_mod


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m visual_pack", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="build a pack")
    b.add_argument("--out", type=Path, required=True, help="pack folder to create")
    b.add_argument("--area", action="append", required=True,
                   help="bbox:W,S,E,N | point:LON,LAT,KM | file.geojson (repeatable)")  # fmt: skip
    b.add_argument("--cache", type=Path, help="download cache (default: <out>/../cache)")
    b.add_argument("--distractors", type=int, default=0,
                   help="add this many embeddings from outside the areas (no imagery): for testing")  # fmt: skip
    b.add_argument("--workers", type=int, default=8, help="parallel downloads")
    b.add_argument("--threads", type=int, default=0, help="FAISS threads (default: all cores)")
    b.add_argument("--seed", type=int, default=0)
    b.add_argument("--no-models", action="store_true", help="don't copy model weights into the pack")
    b.add_argument("--replace", action="store_true", help="replace an existing pack")
    c = sub.add_parser("check", help="verify a pack's files against its manifest")
    c.add_argument("pack", type=Path)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.command == "build":
        from visual_pack.build import build

        areas = [a for spec in args.area for a in areas_mod.parse(spec)]
        manifest = build(
            args.out, args.cache or args.out.parent / "cache", areas, distractors=args.distractors,
            workers=args.workers, threads=args.threads, seed=args.seed, models=not args.no_models,
            replace=args.replace,
        )  # fmt: skip
        print(json.dumps({k: manifest[k] for k in ("counts", "index", "sources")}, indent=1))
        return 0

    from app.services.visual.pack import ReferencePack

    pack = ReferencePack(args.pack)
    problems = pack.check()
    print(json.dumps({"counts": pack.manifest["counts"], "index": pack.manifest["index"]["factory"]}, indent=1))
    for p in problems:
        print(p, file=sys.stderr)
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
