"""Step 1, rasters: rotated geotransforms, world files, .aux.xml, RPC models, GCPs, NITF, DEM."""

from __future__ import annotations

import io
import math

import numpy as np
import pytest
import rasterio
from PIL import Image as PILImage
from rasterio.control import GroundControlPoint
from rasterio.crs import CRS
from rasterio.transform import Affine
from shapely.geometry import Polygon, box

from app.ingest.validation import sniff_family
from app.services.metadata import MetadataStep
from app.services.metadata_raster import raster_footprint
from app.services.sensor_files import parse_imd, parse_prj, parse_rpb, parse_rpc_txt
from app.services.types import ImageInput
from tests.fixtures import linear_rpc, plain_image_bytes, rpb_text, rpc_tiff_bytes, rpc_txt

UTM40_WKT = CRS.from_epsg(32640).to_wkt()


def _hausdorff_deg(a: Polygon, b: Polygon) -> float:
    return float(a.hausdorff_distance(b))


def _jpeg(size: tuple[int, int] = (100, 80)) -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", size, (30, 60, 90)).save(buf, format="JPEG")
    return buf.getvalue()


# --------------------------------------------------------------------------- map georeferencing

def test_rotated_geotransform_is_not_assumed_north_up() -> None:
    """A geotransform rotated by 30°: the footprint is the rotated square, not its bounding box."""
    size, pixel = 64, 100.0
    angle = math.radians(30)
    transform = Affine(
        pixel * math.cos(angle), pixel * math.sin(angle), 322_000,
        pixel * math.sin(angle), -pixel * math.cos(angle), 2_793_000,
    )  # fmt: skip
    with rasterio.MemoryFile() as mem:
        with mem.open(driver="GTiff", width=size, height=size, count=1, dtype="uint8", crs="EPSG:32640", transform=transform) as ds:
            ds.write(np.zeros((1, size, size), dtype="uint8"))
        data = mem.read()
    cand = raster_footprint(data)
    assert cand is not None and cand.details["rotated"] is True
    from pyproj import Transformer

    tr = Transformer.from_crs("EPSG:32640", "EPSG:4326", always_xy=True)
    corners = [transform @ (c, r) for c, r in ((0, 0), (size, 0), (size, size), (0, size))]
    expected = Polygon([tr.transform(x, y) for x, y in corners])
    # < 1 m: the footprint follows the UTM-straight edges, which bow slightly in lon/lat
    assert _hausdorff_deg(cand.geometry, expected) < 1e-5
    assert cand.geometry.area < expected.envelope.area * 0.8  # really rotated


def test_png_with_world_file_and_prj() -> None:
    world = b"10.0\n0\n0\n-10.0\n322005.0\n2792995.0\n"  # UTM 40N, 10 m pixels; centre of top-left pixel
    cand = raster_footprint(
        plain_image_bytes("PNG"), {"world": world, "prj": UTM40_WKT.encode()}, filename="scene.png"
    )
    assert cand is not None
    assert cand.confidence == pytest.approx(0.97)
    assert cand.details["crsFrom"] == "prj" and cand.details["sourceCrs"] == "EPSG:32640"
    minx, miny, maxx, maxy = cand.geometry.bounds
    assert 55.2 < minx < maxx < 55.25 and 25.2 < miny < maxy < 25.25  # 160 m square near Dubai


def test_world_file_in_degrees_without_crs_needs_review() -> None:
    world = b"0.01\n0\n0\n-0.01\n55.005\n25.995\n"
    cand = raster_footprint(_jpeg(), {"world": world}, filename="photo.jpg")
    assert cand is not None
    assert cand.confidence < 0.6  # below the review threshold: a person confirms it
    assert cand.details["assumedCrs"] is True
    assert cand.geometry.symmetric_difference(box(55.0, 25.2, 56.0, 26.0)).area < 1e-9


def test_world_file_in_metres_without_crs_gives_nothing() -> None:
    world = b"10.0\n0\n0\n-10.0\n322005.0\n2792995.0\n"
    assert raster_footprint(_jpeg(), {"world": world}, filename="photo.jpg") is None


def test_aux_xml_sidecar() -> None:
    aux = (
        b"<PAMDataset><SRS>EPSG:32640</SRS>"
        b"<GeoTransform>322000, 10, 0, 2793000, 0, -10</GeoTransform></PAMDataset>"
    )
    cand = raster_footprint(plain_image_bytes("PNG"), {"aux": aux}, filename="scene.png")
    assert cand is not None and cand.details["georef"] == "geotransform"
    assert cand.details["sourceCrs"] == "EPSG:32640"


def test_step_uses_sidecars_for_jpeg() -> None:
    world = b"10.0\n0\n0\n-10.0\n322005.0\n2792995.0\n"
    image = ImageInput(_jpeg(), "scene.jpg", "image/jpeg", {"world": world, "prj": UTM40_WKT.encode()})
    [cand] = MetadataStep().locate(image)
    assert cand.details["georef"] == "geotransform"


# --------------------------------------------------------------------------- RPC sensor models

def test_embedded_rpc_footprint() -> None:
    cand = raster_footprint(rpc_tiff_bytes(linear_rpc()))
    assert cand is not None
    assert cand.details["georef"] == "rpc" and cand.confidence == pytest.approx(0.9)
    assert cand.geometry.symmetric_difference(box(55.0, 25.0, 56.0, 26.0)).area < 1e-9
    assert cand.details["heightM"] == pytest.approx(30.0)
    assert cand.details["shiftPer100mM"] == pytest.approx(0.0, abs=0.01)  # looks straight down


def test_rpc_parallax_reported_for_oblique_view() -> None:
    rpc = linear_rpc(lean=0.5)
    cand = raster_footprint(rpc_tiff_bytes(rpc))
    assert cand is not None
    # 0.5 normalised samples per normalised height: 100 m -> 0.5 * (100 / height_scale) * long_scale
    expected = 0.5 * 100 / rpc.height_scale * rpc.long_scale * 111_320 * math.cos(math.radians(25.5))
    assert cand.details["shiftPer100mM"] == pytest.approx(expected, rel=0.02)
    assert "terrain 100 m higher or lower" in (cand.label or "")


@pytest.mark.parametrize("kind,maker", [("rpb", rpb_text), ("rpc", rpc_txt)])
def test_rpc_sidecar_next_to_plain_tiff(kind: str, maker) -> None:  # type: ignore[no-untyped-def]
    rpc = linear_rpc()
    cand = raster_footprint(rpc_tiff_bytes(None), {kind: maker(rpc).encode()}, filename="scene.tif")
    assert cand is not None and cand.details["georef"] == "rpc"
    assert cand.geometry.symmetric_difference(box(55.0, 25.0, 56.0, 26.0)).area < 1e-9


def test_rpb_sidecar_next_to_jpeg_parsed_by_us() -> None:
    """GDAL ignores .RPB next to JPEG; the step parses it itself."""
    image = ImageInput(_jpeg(), "scene.jpg", "image/jpeg", {"rpb": rpb_text(linear_rpc()).encode()})
    [cand] = MetadataStep().locate(image)
    assert cand.details["georef"] == "rpc"
    assert cand.geometry.symmetric_difference(box(55.0, 25.0, 56.0, 26.0)).area < 1e-9


def test_nitf_with_rpc() -> None:
    # NITF stores RPC offsets as whole numbers: odd image sizes keep this model's offsets whole
    size = (101, 81)
    data = rpc_tiff_bytes(linear_rpc(size=size), size=size, driver="NITF")
    assert sniff_family(data[:16]) == "nitf"
    [cand] = MetadataStep().locate(ImageInput(data, "scene.ntf", "application/vnd.nitf"))
    assert cand.details["georef"] == "rpc" and cand.details["driver"] == "NITF"
    assert cand.geometry.symmetric_difference(box(55.0, 25.0, 56.0, 26.0)).area < 1e-6


def test_rpc_on_dem(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """With a DEM 500 m above the model's mean height, a leaning view lands further east."""
    dem = tmp_path / "dem.tif"
    with rasterio.open(
        dem, "w", driver="GTiff", width=20, height=20, count=1, dtype="float32", crs="EPSG:4326",
        transform=rasterio.transform.from_bounds(54.0, 24.0, 57.0, 27.0, 20, 20),
    ) as ds:  # fmt: skip
        ds.write(np.full((1, 20, 20), 530.0, dtype="float32"))
    rpc = linear_rpc(lean=0.5)
    flat = raster_footprint(rpc_tiff_bytes(rpc))
    on_dem = raster_footprint(rpc_tiff_bytes(rpc), dem_path=str(dem))
    assert flat is not None and on_dem is not None
    assert on_dem.confidence == pytest.approx(0.95) and on_dem.details["dem"] is True
    shift_deg = on_dem.geometry.centroid.x - flat.geometry.centroid.x
    expected_deg = 0.5 * (500 / rpc.height_scale) * rpc.long_scale  # lean * normalised height * long_scale
    assert abs(shift_deg) == pytest.approx(expected_deg, rel=0.05)


# --------------------------------------------------------------------------- GCPs

def test_many_gcps_on_rotated_image() -> None:
    """Twelve GCPs from a 20°-rotated grid: GDAL's GCP transformer recovers the rotated outline."""
    width, height = 120, 90
    angle = math.radians(20)
    lon0, lat0, step = 55.0, 25.4, 0.001

    def ground(col: float, row: float) -> tuple[float, float]:
        x, y = col * step, -row * step
        return lon0 + x * math.cos(angle) - y * math.sin(angle), lat0 + x * math.sin(angle) + y * math.cos(angle)

    gcps = [
        GroundControlPoint(row=r, col=c, x=ground(c, r)[0], y=ground(c, r)[1])
        for r in (0, 30, 60, 90) for c in (0, 60, 120)
    ]  # fmt: skip
    with rasterio.MemoryFile() as mem:
        with mem.open(driver="GTiff", width=width, height=height, count=1, dtype="uint8") as ds:
            ds.write(np.zeros((1, height, width), dtype="uint8"))
            ds.gcps = (gcps, CRS.from_epsg(4326))
        data = mem.read()
    cand = raster_footprint(data)
    assert cand is not None and cand.details["gcpCount"] == 12
    expected = Polygon([ground(c, r) for c, r in ((0, 0), (width, 0), (width, height), (0, height))])
    assert _hausdorff_deg(cand.geometry, expected) < 1e-9


# --------------------------------------------------------------------------- sidecar parsers

def test_rpb_and_rpc_txt_round_trip() -> None:
    rpc = linear_rpc(lean=0.25)
    for parsed in (parse_rpb(rpb_text(rpc)), parse_rpc_txt(rpc_txt(rpc))):
        assert parsed is not None
        assert parsed.line_off == pytest.approx(rpc.line_off)
        assert parsed.samp_num_coeff == pytest.approx(rpc.samp_num_coeff)


def test_incomplete_rpc_files_are_rejected() -> None:
    assert parse_rpb('lineOffset = 1;\nsampOffset = 2;') is None
    assert parse_rpc_txt("LINE_OFF: 1\nLINE_NUM_COEFF_1: 0.5\n") is None


def test_parse_imd() -> None:
    imd = (
        'satId = "WV03";\nBEGIN_GROUP = IMAGE_1\n\tfirstLineTime = 2015-04-02T13:47:18.554775Z;\n'
        "\tmeanSunEl = 40.1;\n\tmeanOffNadirViewAngle = 28.1;\n\tcloudCover = 0.003;\nEND_GROUP = IMAGE_1\n"
    )
    assert parse_imd(imd) == {
        "satellite": "WV03",
        "acquired": "2015-04-02T13:47:18.554775Z",
        "sunElevationDeg": 40.1,
        "offNadirDeg": 28.1,
        "cloudCover": 0.003,
    }


def test_parse_prj_esri_and_garbage() -> None:
    esri = 'PROJCS["WGS_1984_UTM_Zone_40N",GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137.0,298.257223563]],PRIMEM["Greenwich",0.0],UNIT["Degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],PARAMETER["False_Easting",500000.0],PARAMETER["False_Northing",0.0],PARAMETER["Central_Meridian",57.0],PARAMETER["Scale_Factor",0.9996],PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]'
    crs = parse_prj(esri)
    assert crs is not None and crs.is_projected
    assert parse_prj("not a crs") is None
