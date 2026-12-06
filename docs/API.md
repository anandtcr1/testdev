# SatelliteImageClassifier API v1: guide for the World Map app

SatelliteImageClassifier works out which country or countries a satellite image covers.
This page covers what the World Map app needs from the API.

- **Base URL:** `http://<host>:8088/api/v1` in production (Nginx), or `http://<host>:8080/api/v1` when talking to the backend container directly
- **Interactive docs (OpenAPI):** `/docs`. The machine-readable schema is at `/openapi.json`.
- **Format:** JSON with camelCase field names. Timestamps are ISO 8601 in UTC.
- **Geometry:** always GeoJSON in WGS84 (EPSG:4326), with coordinates in `[lon, lat]` order.
- **CORS:** your app's origin must be listed in the server's `CORS_ORIGINS` setting.
- **Authentication:** every endpoint except `/health`, `/auth/config` and `/auth/login` needs your application's API key in the `X-API-Key` header (or `Authorization: Bearer <key>`). The service administrator gives you the key, as described in [AUTH.md](AUTH.md#applications-calling-the-api). A missing or wrong key gives `401`; a missing role gives `403`. The `previewUrl` and `fileUrl` in results are signed links that work without a key for 1–2 hours.

## The image result

`GET /api/v1/images/{id}` returns one image result:

```json
{
  "imageId": "9fdd37f0-b81f-4c21-bc76-9398e5ce24a0",
  "source": "folder",
  "sourcePath": "/data/watch/2026/12/dubai_01.tif",
  "originalFilename": "dubai_01.tif",
  "status": "completed",
  "method": "metadata",
  "confidence": 0.97,
  "locationLabel": "geotransform (EPSG:4326)",
  "latitude": 24.4125,
  "longitude": 55.6125,
  "placeName": "Al Ain, Abu Dhabi Emirate, United Arab Emirates",
  "address": {
    "road": null, "village": null, "town": null, "city": "Al Ain", "suburb": null,
    "county": null, "district": null, "state": "Abu Dhabi Emirate", "stateCode": "AE-AZ", "stateType": "Emirate",
    "postcode": null, "country": "United Arab Emirates", "countryCode": "AE",
    "detail": "suburb", "sources": ["natural_earth", "nominatim"]
  },
  "countries": [
    {"iso": "AE", "iso3": "ARE", "name": "United Arab Emirates", "coverage": 0.64},
    {"iso": "OM", "iso3": "OMN", "name": "Oman", "coverage": 0.36}
  ],
  "footprint": {"type": "Polygon", "coordinates": [[[55.6, 24.4], [55.625, 24.4], "..."]]},
  "duplicateOf": null,
  "errorMessage": null,
  "fileHash": "40cbc88a…",
  "fileSize": 717107,
  "mimeType": "image/tiff",
  "detectedAt": "2026-12-04T08:48:46Z",
  "processedAt": "2026-12-04T08:48:47Z",
  "createdAt": "2026-12-04T08:48:46Z",
  "updatedAt": "2026-12-04T08:48:47Z"
}
```

| Field | Meaning |
|---|---|
| `source` | `folder` (copied into the shared folder) or `upload` (uploaded manually) |
| `status` | `detected` (queued), `processing`, `completed`, `needs_review`, `failed` or `duplicate` |
| `method` | How the location was found: `metadata` (GeoTIFF/JP2 georeferencing), `exif` (GPS tag), `ocr`, `visual` or `manual` (confirmed by a user). `null` if no location was found. |
| `locationLabel` | What the location is based on, in plain words: the georeferencing type, "EXIF GPS position", the matched map labels for OCR (e.g. "Koottala Rd, Edapalam Rd"), or "Confirmed by a user". |
| `latitude`, `longitude` | Centre of the footprint (WGS84, decimal degrees): the point itself, or the polygon's centroid. `null` when no location is known. |
| `placeName` | Full readable name of the place at that centre, e.g. "Pattikad, Thrissur, Kerala, 680652, India". |
| `address` | That place broken into parts, all optional: `houseNumber`, `road`, `hamlet`, `neighbourhood`, `quarter`, `suburb`, `cityDistrict`, `village`, `town`, `city`, `municipality`, `county`, `district`, `state` (with `stateCode` ISO 3166-2 and `stateType`, e.g. Emirate), `region`, `postcode`, `country`, `countryCode`. Which parts exist depends on the country and on `detail`. |
| `address.detail` | How fine the address is: `building`, `street`, `suburb`, `city`, `county`, `state` or `country`. It follows the location's precision: exact points (EXIF, coordinates, user clicks) go down to the building; OCR place-name areas stop at suburb/village because they are approximate; large rasters stop at city, county or state. |
| `address.sources` | `natural_earth`: country and state from built-in boundaries (always available, also offline). `nominatim`: finer parts from the reverse geocoder, when one is configured and reachable. |
| `confidence` | From 0 to 1. A result below the review threshold (default 0.6) gets status `needs_review`. |
| `countries` | Sorted by `coverage`, largest first. `coverage` is the share of the image's area inside that country, measured on the ellipsoid. If part of the image is sea, the shares add up to less than 1. |
| `footprint` | A `Polygon` for georeferenced rasters. For `ocr` results from place names, an *estimated* `Polygon` of the screenshot's area: approximate in scale and position (often within 1–2 km), so consider drawing it differently. A `Point` for EXIF photos, coordinates read from a screenshot and manual point confirmations; these get exactly one country, with coverage 1.0. `null` when no location is known. |
| `previewUrl`, `fileUrl` | Relative links to the PNG preview and the original file. They're signed (`exp`, `sig`) when login is on, so they work directly in `<img src>` or as a download link, without a key, for 1–2 hours. |
| `duplicateOf` | Set when `status` is `duplicate`. Points to the original image with identical content. A duplicate has no footprint of its own, so don't plot it. |

**Which images to plot:** those with status `completed`. Images with `needs_review` may carry a weak suggested footprint; it's your choice whether to show them, for example with a different style.

## Push notifications

To be notified the moment an image arrives or gets a location, without polling, subscribe to the message broker: see [EVENTS.md](EVENTS.md).

## Endpoints

| Method and path | Purpose |
|---|---|
| `GET /images` | List images, newest first, paginated. Returns `{items, total, page, pageSize}`. |
| `GET /images/{id}` | One full result, as above |
| `GET /images/{id}/file` | Original file, streamed. With `?redirect=true` you get a 307 to a temporary download URL instead; `?download=true` makes the browser download the file. |
| `GET /images/{id}/preview` | PNG preview, at most 1024 px. Also works for GeoTIFF and JP2, which browsers can't display. |
| `POST /images` | Upload: multipart form with one or more `files` fields. Responds 201 with `{items:[{filename, accepted, imageId, status, duplicateOf, error}]}`, or 422 if no file was accepted. |
| `POST /images/{id}/confirm` | Set the location by hand. Body: `{"geometry": <GeoJSON Point, Polygon or MultiPolygon>}`. Sets method `manual`, confidence 1.0 and status `completed`, recomputes the countries, and returns the updated result. |
| `POST /images/{id}/reprocess` | Run the pipeline again (202). Returns 409 for duplicates. |
| `GET /countries` | Countries that have images: `[{iso, iso3, name, imageCount}]` |
| `GET /countries/{iso}/images` | GeoJSON `FeatureCollection` of the images covering a country. Accepts an alpha-2 or alpha-3 code. Returns 404 for an unknown code. Feature properties include `latitude`, `longitude`, `placeName` and `state`. |
| `GET /watcher/status` | Shared-folder watcher: folder path, `running`, `available`, mode, `lastScanAt`, counts, `lastError` |
| `POST /watcher/rescan` | Ask for an immediate full rescan (202) |
| `GET /health` | `{"status":"ok"|"degraded","checks":{database,queue,storage}}`. Returns 503 if any check fails. |

### `GET /images` filters

| Query parameter | Example |
|---|---|
| `country` | `AE` or `ARE` |
| `status` (repeatable) | `status=completed&status=needs_review` |
| `method` (repeatable) | `metadata` |
| `source` | `folder` or `upload` |
| `dateFrom`, `dateTo` | ISO 8601, applied to `detectedAt` (`dateFrom` is inclusive, `dateTo` exclusive) |
| `updatedSince` | ISO 8601, applied to `updatedAt` (inclusive). Use this to poll for changes. |
| `q` | Text search in the filename or source path |
| `page`, `pageSize` | Defaults are 1 and 50; `pageSize` can be at most 500 |

### `GET /countries/{iso}/images` feature

Each feature looks like this:

```json
{
  "type": "Feature",
  "id": "9fdd37f0-…",
  "geometry": {"type": "Polygon", "coordinates": ["…"]},
  "properties": {
    "imageId": "9fdd37f0-…", "filename": "dubai_01.tif", "source": "folder",
    "sourcePath": "/data/watch/2026/12/dubai_01.tif", "status": "completed",
    "method": "metadata", "confidence": 0.97,
    "coverage": 0.36,
    "countries": [{"iso": "AE", "iso3": "ARE", "name": "United Arab Emirates", "coverage": 0.64}, "…"],
    "detectedAt": "…", "processedAt": "…"
  }
}
```

`properties.coverage` is the share of the image inside the requested country. Optional parameters: `status` (repeatable) and `limit` (default 1000).

## Examples

```bash
# Completed images in Oman, as a list
curl "http://HOST:8088/api/v1/images?country=OM&status=completed"

# Map layer for the UAE
curl "http://HOST:8088/api/v1/countries/AE/images?status=completed"

# Confirm a location for an image that needs review
curl -X POST "http://HOST:8088/api/v1/images/<id>/confirm" \
     -H "Content-Type: application/json" \
     -d '{"geometry": {"type": "Point", "coordinates": [55.27, 25.20]}}'

# Upload
curl -F "files=@scene1.tif" -F "files=@photo.jpg" "http://HOST:8088/api/v1/images"
```

## Updating your map

New results arrive asynchronously as images are copied into the shared folder.
Poll `GET /images?updatedSince=<time of your last poll>` every few seconds. This returns new images and any whose result changed, for example after processing finishes, a manual confirmation, or a reprocess.
Or simply re-fetch `GET /countries/{iso}/images` for the countries on screen.
