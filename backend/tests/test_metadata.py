"""Step 1: metadata extraction (GeoTIFF via rasterio, EXIF GPS)."""

from __future__ import annotations

import pytest
from shapely.geometry import box

from app.models import LocationMethod
from app.services.metadata import MetadataStep, exif_gps_point, raster_footprint
from app.services.pipeline import DEFAULT_STEPS, choose_candidate
from app.services.types import ImageInput
from tests.fixtures import (
    DUBAI,
    gcp_geotiff_bytes,
    geotiff_bytes,
    image_with_gps_bytes,
    plain_image_bytes,
    plain_tiff_bytes,
)


def test_geotiff_wgs84_footprint() -> None:
    cand = raster_footprint(geotiff_bytes((55.0, 25.0, 55.5, 25.4)))
    assert cand is not None
    assert cand.method is LocationMethod.METADATA
    assert cand.confidence == pytest.approx(0.97)
    assert cand.geometry.geom_type == "Polygon"
    assert cand.geometry.symmetric_difference(box(55.0, 25.0, 55.5, 25.4)).area < 1e-9
    assert cand.details["sourceCrs"] == "EPSG:4326"


def test_geotiff_utm_is_reprojected_to_wgs84() -> None:
    # ~10 km square around Dubai in UTM zone 40N
    cand = raster_footprint(geotiff_bytes((322_000, 2_783_000, 332_000, 2_793_000), crs="EPSG:32640"))
    assert cand is not None
    minx, miny, maxx, maxy = cand.geometry.bounds
    assert 55.1 < minx < maxx < 55.4
    assert 25.1 < miny < maxy < 25.3
    assert cand.geometry.centroid.distance(cand.geometry.centroid) == 0
    assert cand.details["sourceCrs"] == "EPSG:32640"


def test_geotiff_with_gcps() -> None:
    cand = raster_footprint(gcp_geotiff_bytes((55.0, 25.0, 55.5, 25.4)))
    assert cand is not None
    assert cand.confidence == pytest.approx(0.85)
    assert cand.details["georef"] == "gcps"
    assert cand.geometry.symmetric_difference(box(55.0, 25.0, 55.5, 25.4)).area < 1e-6


def test_tiff_without_georeferencing_returns_none() -> None:
    assert raster_footprint(plain_tiff_bytes()) is None
    assert MetadataStep().locate(ImageInput(plain_tiff_bytes(), "plain.tif", "image/tiff")) == []


@pytest.mark.parametrize("fmt,mime", [("JPEG", "image/jpeg"), ("PNG", "image/png")])
def test_exif_gps_point(fmt: str, mime: str) -> None:
    lon, lat = DUBAI
    data = image_with_gps_bytes(lat, lon, fmt=fmt)
    cands = MetadataStep().locate(ImageInput(data, f"photo.{fmt.lower()}", mime))
    assert len(cands) == 1
    cand = cands[0]
    assert cand.method is LocationMethod.EXIF
    assert cand.geometry.geom_type == "Point"
    assert cand.geometry.x == pytest.approx(lon, abs=1e-4)
    assert cand.geometry.y == pytest.approx(lat, abs=1e-4)


def test_exif_southern_western_hemisphere() -> None:
    cand = exif_gps_point(image_with_gps_bytes(-33.8568, -70.6483))  # Santiago
    assert cand is not None
    assert cand.geometry.x == pytest.approx(-70.6483, abs=1e-4)
    assert cand.geometry.y == pytest.approx(-33.8568, abs=1e-4)


def test_image_without_metadata_falls_through_all_steps() -> None:
    image = ImageInput(plain_image_bytes("JPEG"), "screenshot.jpg", "image/jpeg")
    assert choose_candidate(DEFAULT_STEPS, image, threshold=0.6) is None
