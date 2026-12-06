"""Parsers for the small text files that come with raw satellite scenes.

GDAL reads these itself for TIFF, JPEG 2000 and NITF. They are parsed here too because GDAL
ignores them next to JPEG and PNG files, and because the image-acquisition details (off-nadir
angle, cloud cover, date) are shown to users.

* .RPB      DigitalGlobe/Maxar RPC00B model:    lineOffset = 14203; lineNumCoef = (...);
* _RPC.TXT  "LINE_OFF: 14203.00 pixels" style (Airbus, Planet, GDAL's own writer)
* .IMD      DigitalGlobe/Maxar image metadata:  meanOffNadirViewAngle = 23.4;
* .prj      ESRI or OGC WKT coordinate system next to a world file
"""

from __future__ import annotations

import logging
import re
from typing import Any

from pyproj import CRS
from pyproj.exceptions import CRSError
from rasterio.rpc import RPC

LOG = logging.getLogger(__name__)

_RPB_SCALARS = {
    "lineOffset": "line_off",
    "sampOffset": "samp_off",
    "latOffset": "lat_off",
    "longOffset": "long_off",
    "heightOffset": "height_off",
    "lineScale": "line_scale",
    "sampScale": "samp_scale",
    "latScale": "lat_scale",
    "longScale": "long_scale",
    "heightScale": "height_scale",
}
_RPB_COEFFS = {
    "lineNumCoef": "line_num_coeff",
    "lineDenCoef": "line_den_coeff",
    "sampNumCoef": "samp_num_coeff",
    "sampDenCoef": "samp_den_coeff",
}
_TXT_SCALARS = {key.upper(): key for key in _RPB_SCALARS.values()}
_ASSIGNMENT = re.compile(r"(\w+)\s*=\s*(\([^)]*\)|\"[^\"]*\"|[^;\n]+)\s*;?")


def _rpc(values: dict[str, Any]) -> RPC | None:
    try:
        rpc = RPC(**values)
    except TypeError:
        return None
    if any(len(getattr(rpc, name)) != 20 for name in _RPB_COEFFS.values()):
        return None
    return rpc


def parse_rpb(text: str) -> RPC | None:
    """RPC model from a Maxar .RPB file, or None if it is incomplete."""
    values: dict[str, Any] = {}
    for key, raw in _ASSIGNMENT.findall(text):
        try:
            if key in _RPB_SCALARS:
                values[_RPB_SCALARS[key]] = float(raw)
            elif key in _RPB_COEFFS:
                values[_RPB_COEFFS[key]] = [float(v) for v in raw.strip("()").replace("\n", " ").split(",") if v.strip()]
        except ValueError:
            return None
    return _rpc(values)


def parse_rpc_txt(text: str) -> RPC | None:
    """RPC model from a "_RPC.TXT" file (KEY: value [unit] per line), or None if incomplete."""
    values: dict[str, Any] = {}
    coeffs: dict[str, dict[int, float]] = {name: {} for name in _RPB_COEFFS.values()}
    for line in text.splitlines():
        key, sep, rest = line.partition(":")
        if not sep or not rest.split():
            continue
        key = key.strip().upper()
        try:
            number = float(rest.split()[0])
        except ValueError:
            continue
        if key in _TXT_SCALARS:
            values[_TXT_SCALARS[key]] = number
            continue
        match = re.fullmatch(r"(LINE|SAMP)_(NUM|DEN)_COEFF_(\d+)", key)
        if match:
            coeffs[f"{match[1].lower()}_{match[2].lower()}_coeff"][int(match[3])] = number
    for name, by_index in coeffs.items():
        if sorted(by_index) != list(range(1, 21)):
            return None
        values[name] = [by_index[i] for i in range(1, 21)]
    return _rpc(values)


def parse_imd(text: str) -> dict[str, Any]:
    """Acquisition details from a Maxar .IMD file: off-nadir angle, cloud cover, time, satellite."""
    wanted = {
        "meanOffNadirViewAngle": "offNadirDeg",
        "cloudCover": "cloudCover",
        "firstLineTime": "acquired",
        "satId": "satellite",
        "meanSunEl": "sunElevationDeg",
    }
    out: dict[str, Any] = {}
    for key, raw in _ASSIGNMENT.findall(text):
        if key in wanted and wanted[key] not in out:
            value = raw.strip().strip('"')
            try:
                out[wanted[key]] = float(value) if key not in ("firstLineTime", "satId") else value
            except ValueError:
                continue
    return out


def parse_prj(text: str) -> CRS | None:
    """Coordinate system from a .prj file (ESRI or OGC WKT), or None if unreadable."""
    try:
        return CRS.from_user_input(text.strip())
    except CRSError:
        LOG.info("Unreadable .prj file")
        return None
