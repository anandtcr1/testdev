# How images are located from their metadata

The first pipeline step reads location information that comes with the image: inside the file,
or in small metadata files next to it. When this works, the result is exact and needs no review.
If the step finds nothing, the image goes on to the OCR step, then to review.

## What is read

| Image | What gives the location | Result | Confidence |
|---|---|---|---|
| GeoTIFF, JPEG 2000 (`.jp2`) | Coordinate system + geotransform inside the file | Exact footprint | 0.97 |
| Any image + world file (`.tfw`, `.jgw`, `.pgw`, `.j2w`, `.wld`) + `.prj` | Geotransform from the world file, coordinate system from `.prj` | Exact footprint | 0.97 |
| Any image + `.aux.xml` | Coordinate system and geotransform (or GCPs, or RPC) written by GDAL/QGIS/ArcGIS | Exact footprint | 0.97 |
| Raw satellite scene: TIFF or NITF (`.ntf`) with an RPC sensor model inside, or `.RPB` / `_RPC.TXT` next to it | The sensor model, projected onto the ground | Footprint | 0.9 (0.95 with a DEM) |
| Image with ground control points (GCPs) | A transformation fitted to the GCPs | Footprint | 0.85 |
| Drone photo (DJI, Autel and others writing DJI-style XMP) | GPS position, height above take-off, gimbal angles, focal length | Footprint on the ground | 0.9 straight down, 0.85 oblique, 0.7 if the view reaches the horizon |
| Photo with only EXIF GPS | The camera position | Point | 0.9 |
| Image + world file **without** `.prj` | If the numbers look like degrees, WGS84 is assumed | Footprint, **needs review** | 0.5 |

Images whose rows don't run east–west (rotated rasters, raw scenes in sensor geometry, drone
photos facing any direction) are handled: the footprint follows the image outline point by point.

Raw scenes are often padded with black fill to whole tiles (Maxar adds up to about 1000 pixels,
around 300 m, on the right and bottom). Edge rows and columns that are black in every band are
left out of the footprint; `locationDetails.validWindow` gives the pixel area used
(`[col0, row0, col1, row1]`). This takes 2–11 s for a 2 GB WorldView-3 scene.

`.IMD` files (Maxar) are read for the off-nadir angle, cloud cover, satellite and acquisition
time. These are shown in the result's `locationDetails.sensor`.

## Delivering metadata files with images

Put the metadata files **next to the image, with the same name**:

```
scene.tif          scene.tfw  scene.prj          (world file + coordinate system)
scene.tif          scene.tif.aux.xml             (or scene.aux.xml)
16FEB20...P001.NTF                               (RPC inside the NITF: nothing else needed)
16FEB20...P001.TIF 16FEB20...P001.RPB  .IMD      (Maxar delivery)
photo.jpg          photo_RPC.TXT
```

- Letter case doesn't matter (`SCENE.TFW` works for `scene.tif`).
- **Shared folder:** copy the metadata files **before or together with** the image. The watcher
  waits until the image has stopped changing, then takes the files present next to it at that
  moment. A file that arrives later is not used; reprocessing doesn't pick it up either.
  With `POST_PROCESS_ACTION=move`, the metadata files move with their image.
- **Upload page:** select the image and its metadata files together. A metadata file uploaded on
  its own is rejected.
- A copy of an image that is already known is recorded as a duplicate, even if it brings metadata
  files the first copy lacked. Delete the first copy and upload again, or place it on the map.

## How accurate it is

Measured on the location test set ([TESTSET.md](TESTSET.md)), 291 files: 8 real WorldView-3 raw
scenes (and 24 crops of them in four formats), 23 Sentinel-2 crops from six regions in every
map-georeferencing form, 15 real drone photos with surveyed ground control points, and 32
synthetic drone photos. 289 pass; the two that don't are explained under *Drone photos*.

| Source | Measured error | Main limitation |
|---|---|---|
| Map georeferencing (GeoTIFF, world file + `.prj`, `.aux.xml`, GCPs), rotated or not | 0.00 m (exact) | As good as the file's own georeferencing |
| RPC sensor model, near nadir (1–5°) | 1–2 m | Provider's model accuracy (WorldView-3: about 3–5 m) |
| RPC sensor model, 16–43° off-nadir, no DEM | 8–37 m, growing with relief and angle | Terrain not modelled (see below) |
| Drone photo, RTK GPS (Autel EVO II RTK, pitch −80°) | 0.4–1.1 m | Flat-ground assumption, lens distortion |
| Drone photo, consumer GPS (DJI Phantom 3, pitch −75°) | 4–6 m | The drone's GPS: a shift of about 5 m common to all photos; the camera geometry adds 1.5–2 m |

The RPC errors are measured against the same sensor model projected onto a terrain model, so
they show the cost of working without a DEM, not the provider's own model error. As an
independent check, the full-scene outlines agree with Maxar's own footprint files to 5–38 m.

### Raw scenes in hilly terrain: the DEM setting

A raw scene's sensor model maps each pixel to a line of sight. Where that line meets the ground
depends on the ground height. Without an elevation model, the step uses the scene's mean height
(the model's `HEIGHT_OFF`). Ground higher or lower than that is placed sideways, more the further
off-nadir the scene was taken: `locationDetails.shiftPer100mM` gives the shift per 100 m of height
difference for that scene. Measured on WorldView-3:

| Off-nadir angle | 1° | 5° | 16° | 24° | 28° | 43° |
|---|---|---|---|---|---|---|
| Shift per 100 m of height difference | 2 m | 10 m | 33 m | 50 m | 60 m | 113 m |

For better footprints in mountains, set `METADATA_DEM_PATH` to an elevation model covering your
area: any GDAL raster (GeoTIFF, VRT of tiles) with heights **above the WGS84 ellipsoid**. Copernicus
GLO-30 or SRTM give heights above the geoid (EGM2008/EGM96): add the geoid height first, or the
footprint shifts by up to tens of metres (for example −35 m at San Diego, +16 m at Buenos Aires).
The DEM must be readable by the worker (in Docker, put it in `config/`).

### Drone photos

The footprint is computed from a simple camera model:
- the camera sits at the GPS position, `RelativeAltitude` metres above **flat ground at the
  take-off height**; ground lower or higher than the take-off point makes the footprint larger
  or smaller, and shifts it for oblique photos;
- lens distortion is ignored (errors grow towards the image corners);
- the gimbal angles are taken as recorded (`GimbalYawDegree` 0 = north, clockwise;
  `GimbalPitchDegree` −90 = straight down).

The part of an oblique view beyond `DRONE_MAX_RANGE_M` (default 2000 m), or above the horizon,
is cut off. Photos without gimbal angles or a focal length get the GPS point only.

The footprint can only be as good as the drone's GPS. In the test set, two DJI Phantom 3 photos
miss the test's limit (5 % of the height + 2 m, here 5.1 m) by a small margin: 5.1 m and 6.2 m.
Their errors are almost entirely a shift shared by all photos of that flight (GPS bias); after
removing it, 1.5–2 m remain.

## What is not read (yet)

- Airbus DIMAP primary products whose RPC model is only in `RPC_*.XML` (put the JP2's GDAL
  `.aux.xml` or an `_RPC.TXT` next to it instead).
- Satellite SAR products in slant-range geometry (SICD, Sentinel-1 SLC).
- Footprints crossing the 180° meridian are not split.
