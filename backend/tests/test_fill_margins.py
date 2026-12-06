"""Fill margins (tile padding) of raw scenes are left out of the footprint."""

from __future__ import annotations

import json

import numpy as np
import pytest
from shapely.geometry import shape

from app.services.metadata_raster import open_raster, raster_footprint, rpc_outline, valid_window
from tests.fixtures import linear_rpc, rpc_tiff_bytes

BOUNDS = (-58.5, -34.7, -58.45, -34.65)


def _tiff(arr: np.ndarray) -> bytes:
    rpc = linear_rpc(BOUNDS, (arr.shape[2], arr.shape[1]), 20.0, 0.0)
    return rpc_tiff_bytes(rpc, (arr.shape[2], arr.shape[1]), "GTiff", pixels=arr)


@pytest.mark.parametrize("window", [(0, 0, 2913, 2519), (37, 0, 3000, 3000), (0, 411, 3000, 2999), (5, 6, 2990, 2001)])
def test_padding_is_found_exactly(window: tuple[int, int, int, int]) -> None:
    rng = np.random.default_rng(3)
    arr = np.zeros((3, 3000, 3000), dtype="uint8")
    c0, r0, c1, r1 = window
    arr[:, r0:r1, c0:c1] = rng.integers(1, 255, (3, r1 - r0, c1 - c0))
    arr[:, r0 + 50 : r0 + 400, c0 + 10 : c0 + 300] = 0  # dark area inside the image stays
    data = _tiff(arr)
    with open_raster(data, "image.tif", {}) as ds:
        expected = None if window == (0, 0, 3000, 3000) else window
        assert valid_window(ds) == expected
    found = raster_footprint(data)
    assert found is not None and found.details["validWindow"] == list(window)
    json.dumps(found.details)  # stored in images.location_details
    rpc = linear_rpc(BOUNDS, (3000, 3000), 20.0, 0.0)
    truth = rpc_outline(rpc, 3000, 3000, window=window)
    assert truth is not None and shape(found.geometry.__geo_interface__).symmetric_difference(truth).area < 1e-12


def test_unpadded_scene_has_no_window() -> None:
    arr = np.full((1, 500, 700), 7, dtype="uint8")
    found = raster_footprint(_tiff(arr))
    assert found is not None and "validWindow" not in found.details
