"""Fill latitude/longitude/place name/address for images located before these fields existed.

    docker compose exec worker python scripts/backfill_addresses.py [--all]

Without --all only images with a footprint but no address are updated. Reverse geocoding (if
enabled) is rate limited, so a large backlog takes about one second per image on public Nominatim.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db import get_session_factory  # noqa: E402
from app.models import Image  # noqa: E402
from app.services.address import describe_location  # noqa: E402


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--all", action="store_true", help="recompute every located image")
    args = parser.parse_args()
    session = get_session_factory()()
    query = select(Image).where(Image.footprint.is_not(None), Image.method.is_not(None))
    if not args.all:
        query = query.where(Image.address.is_(None))
    images = session.scalars(query).all()
    logging.info("Updating %d image(s)", len(images))
    for image in images:
        assert image.method is not None
        details = describe_location(session, image.footprint, image.method)
        image.latitude, image.longitude = details.latitude, details.longitude
        image.place_name = details.place_name
        image.address = details.address or None
        session.commit()
        logging.info("%s  %s  %s", image.id, image.original_filename, details.place_name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
