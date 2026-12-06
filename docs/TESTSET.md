# Location test set

Checks the metadata step (step 1 of the pipeline, [LOCATION.md](LOCATION.md)) against known
ground truth on real and synthetic images. It is separate from the unit tests: it downloads
about 6.7 GB of public data once, and it runs in the backend container.

```bash
docker compose run --rm --no-deps -T backend python -m testset.build      # all groups, ~10 min after downloads
docker compose run --rm --no-deps -T backend python -m testset.evaluate   # ~2 min
```

Both take `--dir` (default `/testdata`, which is `./testdata` on the host) and `--groups a,b`.
Building a group replaces its folder and its entries in `manifest.jsonl`; downloads are kept in
`testdata/cache`. The evaluation writes `testdata/report.md` (tables below) and
`testdata/results.jsonl` (one line per file, with every measured value). `testdata/` is not in
git or in Docker images.

The tooling itself is unit-tested offline (`tests/test_testset.py`): every map-georeferencing
variant round-trips through the evaluator, and the application's drone camera is compared with
the test set's independently written camera over nine poses.

## What is in it

| Group | Files | What | Truth |
|---|---|---|---|
| `satellite-rpc` | 128 | 8 WorldView-3 raw scenes (IARPA MVS data, SpaceNet bucket): Buenos Aires (flat), off-nadir 5°, 16°, 28°, 43°; San Diego (hilly, 130–150 m relief), 1°, 16°, 24°, plus a multispectral scene at 24°; four seasons. Each full scene as delivered (NITF, ~2 GB), plus 3 crops of 1536 px each written as NITF with RPC00B, GeoTIFF with RPC tags, TIFF + `.RPB` + `.IMD`, and JPEG + `_RPC.TXT`, plus a stripped JPEG. | The RPC model projected onto the Copernicus GLO-30 DEM, converted to ellipsoid heights. Full scenes: the outline of the valid (non-fill) pixels, found at full resolution; also compared with Maxar's own footprint file (`PIXEL_SHAPE`). |
| `satellite-ortho` | 69 | 23 Sentinel-2 L2A crops (10 km) from the Alps, Kerala, Dubai, Manaus, Iceland, Patagonia: up to three clear scenes from different seasons and one 30–70 % cloudy scene per site. Each as a north-up GeoTIFF, one non-north-up variant in turn (rotated geotransform, GCPs, JPEG + world file + `.prj`, PNG + `.aux.xml`, rotated 17–305°) or a JPEG + world file in degrees without a coordinate system, plus a stripped JPEG. | The georeferencing each file was written with. |
| `drone-real` | 30 | 15 real drone photos from two OpenDroneMap datasets that come with surveyed ground control points: Sheffield (DJI Phantom 3, consumer GPS, pitch −75°) and Helenenschacht (Autel EVO II RTK, pitch −80°), plus stripped copies. | Surveyed GCPs: each GCP's pixel is projected through the photo's pose and compared with the surveyed point. |
| `drone-synthetic` | 64 | 32 photos rendered from four OpenAerialMap drone orthophotos: nadir, oblique (pitch −45° to −70°), yaw all round, roll, and views that reach the horizon; DJI and Autel XMP; focal length as 35 mm-equivalent or calibrated pixels. Plus stripped copies. | The camera that rendered them, written independently of the application's camera code. |

"Stripped" copies have all metadata removed: the step must find nothing, so those images go on to
OCR and review instead of getting a wrong location.

## Pass rules

| Group | Rule |
|---|---|
| satellite-ortho | Outline within one pixel (10 m) of the truth. The world file in degrees must be flagged for review (confidence below the threshold). |
| satellite-rpc | Outline within 5 m + 1.2 × the shift that the terrain's height difference from the model's mean height causes at that scene's viewing angle. The application works without a DEM by default; this is what that costs. |
| drone-real | Median GCP error ≤ 5 % of the flying height + 2 m. |
| drone-synthetic | Outline within 0.5 % of the flying height + 5 cm. |
| stripped | No location found. |

"Outline error" is the Hausdorff distance between the found and true outlines, in metres (local
azimuthal-equidistant projection): the furthest any point of either outline is from the other.

## Results (5 December 2026)

**289 of 291 pass.**

| Group | Result |
|---|---|
| satellite-ortho | All 69 pass, error 0.00 m in every form, rotated or not, every season and cloud cover. |
| satellite-rpc | All 128 pass. Error 1–2 m near nadir; 8–37 m at 16–43° off-nadir, growing with relief and angle as predicted. The full-scene outlines agree with Maxar's own footprint files to 5–38 m (IoU 0.996–0.9995). |
| drone-synthetic | All 64 pass, error 0.000 m (the two camera models agree). |
| drone-real, RTK | 0.4–1.1 m. This confirms the yaw and pitch conventions on real photos. |
| drone-real, consumer GPS | 4–6 m. Two photos fail narrowly (5.13 m and 6.18 m against limits of 5.12 and 5.13 m). The report splits the error into a shift common to all GCPs, about 5 m and the same for the whole flight (the drone's GPS bias), and a residual of 1.5–2 m. The limit was not loosened to make them pass. |

Shift per 100 m of height difference, measured: 2 m at 1° off-nadir, 10 m at 5°, 33 m at 16°,
50 m at 24°, 60 m at 28°, 113 m at 43°.

### What the test set found and fixed

- **Fill padding in raw scenes.** Maxar pads each scene to whole 1024-pixel tiles, so the full
  footprint was up to about 300 m too large on two sides. The step now leaves out edge rows and
  columns that are fill in every band (`locationDetails.validWindow`). Finding the edges needs
  full-resolution reads: decimated JPEG 2000 reads come from reduced wavelet levels, whose blur
  spread about 150 pixels into the fill.
- **NITF crops of RPC scenes.** A crop beyond the model's centre has a negative line or sample
  offset, which the NITF RPC00B header cannot hold. The test-set writer re-centres the model
  exactly; the step reads such files without change.

### Not covered

- Real drone photos with roll ≠ 0 (both datasets fly with roll 0; roll is checked on synthetic
  photos only).
- Drone photos over steep terrain, where the flat-ground assumption breaks down.
- Raw scenes from other providers (Airbus, Planet). The RPC code is generic, but the test set
  has only WorldView-3.
- RPC with a DEM configured (`METADATA_DEM_PATH`): the unit tests cover it, the test set doesn't.

## Sources

| Data | Where |
|---|---|
| WorldView-3 scenes | IARPA Multi-View Stereo 3D Mapping challenge, SpaceNet S3 bucket (`spacenet-dataset/Hosted-Datasets`) |
| Sentinel-2 L2A | Copernicus Sentinel data, via Element 84 Earth Search (AWS) |
| Terrain | Copernicus DEM GLO-30 (AWS); geoid heights from PROJ's EGM2008 grid |
| Drone orthophotos | OpenAerialMap (CC BY 4.0) |
| Drone photos with GCPs | OpenDroneMap sample datasets on GitHub (`pierotofy/drone_dataset_sheffield_cross`, `OpenDroneMap/odm_data_helenenschacht`) |

Check each source's licence before redistributing anything from `testdata/`.

## Code

`backend/testset/`: `sources.py` (what to download), one builder per group
(`satellite_rpc.py`, `satellite_ortho.py`, `drone_real.py`, `drone_synthetic.py`), `geo.py`
(DEM, RPC-on-terrain projection), `writers.py` (every file format and sidecar), `metrics.py`,
`manifest.py`, `build.py`, `evaluate.py`.
