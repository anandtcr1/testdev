# Visual geolocation (step 3)

When an image has no georeferencing (step 1) and no readable place names (step 2), the visual
step looks for the place by comparing the image with a **reference pack**: Sentinel-2 imagery of
the areas you care about, with DINOv2 embeddings of every 2.24 km fragment. Nothing is downloaded
at run time; the pack is built once on a machine with internet access and copied to the server.

## How it works

```
image ──► 8-bit RGB ──► for each assumed resolution (VISUAL_GSD_M = 10, 20, 5 m):
                          resample to 10 m ─► 224-px fragments (≤ VISUAL_MAX_FRAGMENTS)
                          ─► DINOv2 embeddings ─► FAISS search in the pack (top 50 each)
                          ─► vote for reference cells ─► best VISUAL_VERIFY_CELLS
                          ─► SIFT check against each cell's imagery and its neighbours
                          ─► passing check: outline, rotation, ground resolution
```

1. **Decode** (`image.py`). Any format GDAL reads, reduced so the long side is at most
   `VISUAL_MAX_SIDE`. Panchromatic images are repeated into three bands, 16-bit images stretched.
2. **Fragments** (`fragments.py`). The ground resolution of an image without metadata is unknown,
   so each value in `VISUAL_GSD_M` is tried in turn: the image is resampled to the pack's 10 m and
   cut into overlapping 224-pixel windows. Resolutions where the image would be smaller than one
   fragment (2.24 km) are skipped.
3. **Search** (`embed.py`, `pack.py`). DINOv2-large embeds each fragment exactly as Major TOM
   embedded the reference imagery; the pack's FAISS index returns the 50 most similar reference
   fragments for each.
4. **Vote** (`retrieve.py`). Each fragment votes for the cells its results come from
   (1 / rank). The best-voted cells with imagery form the shortlist.
5. **Check** (`verify.py`). SIFT keypoints of the query are matched with those of the cell and its
   neighbours (keypoints of each reference image are computed once and cached), and a similarity
   transform (shift, rotation, scale) is fitted with RANSAC. It passes with at least
   `VISUAL_MIN_INLIERS` agreeing matches, a plausible scale, and matches spread over the image.
   The transform maps the image's outline onto the ground.
6. **Stop early.** A check with 100 or more agreeing matches ends the checks; once any check has passed, the remaining assumed resolutions are skipped.

## Results

| Result | Geometry | Confidence | Status |
|---|---|---|---|
| Checked match | the image's outline from the fitted transform | 0.40 at `VISUAL_MIN_INLIERS` agreeing matches, rising to 0.90 at 100 or more | `completed` from 0.6 (about 52 matches with the defaults), else `needs_review` |
| Checked match, but another place nearly as good (≥ 70 % of the matches, more than 2 km away) | as above | × 0.75 | usually `needs_review` |
| No check passed | the most similar reference cell's outline (about 10.7 km) | 0.20 | `needs_review` |
| Step off, pack missing, libraries not installed | — | — | falls through |

`locationDetails` records what was found: the reference cell, its product and date, the number of
agreeing matches, the assumed and measured ground resolution, the rotation, the shortlist of the
five best-voted cells (with their reference dates), and the time taken. The label says whether the
match was checked, e.g. "Visual match: 411 features agree with reference 433U_1102R (20190109)".

## Accuracy

Measured on 6 December 2026 with the `testsites` pack (below) on a 16-thread CPU, using the
stripped copies of the location test set ([TESTSET.md](TESTSET.md)): JPEGs with all metadata
removed, so the step has only the pixels.

**Sentinel-2 crops (10 km, 1024 px, 2023, other dates than the reference): 16 of 23 placed.**

| Site | Placed | Agreeing matches | Position error |
|---|---|---|---|
| Kerala | 4 of 4 (one 63 % cloudy) | 116–512 | 5–8 m |
| Dubai | 4 of 4 (one 59 % cloudy) | 250–732 | 2–5 m |
| Iceland | 4 of 4 (one 47 % cloudy) | 113–277 | 3–16 m |
| Manaus | 2 of 3: the 52 % cloudy scene is missed | 497–710 | 7–9 m |
| Patagonia | 2 of 4: winter snow and a 60 % cloudy scene are missed | 66–461 | 3–5 m |
| Alps | 0 of 4: the reference is a snowy November 2017 scene | — | — |

- Every placed image is within 16 m of the truth (median 5 m); the footprint of a stored result
  overlaps the true outline almost exactly (IoU 0.9986 in the end-to-end run through the watch
  folder). The measured ground resolution was 10.00 ± 0.01 m.
- 15 of the 16 passed at the first assumed resolution and confidence 0.90; one with 66 matches
  (confidence 0.71). All 16 reach `completed`.
- The 7 misses are season and cloud: the reference shows snow the query does not (or the
  reverse), or half the query is cloud. They get the unconfirmed suggestion (0.20) and go to
  review.

**Images the pack cannot contain: 0 of 18 wrongly placed.** Stripped drone photos (real and
synthetic, 7 places) and WorldView-3 crops (0.3 m: Buenos Aires and San Diego, which *are* in the
pack, but at a scale it cannot match). No shortlisted cell gave even a 12-match plausible fit, so
`VISUAL_MIN_INLIERS=20` has a wide margin, and the weakest correct match (66) is well above it.

**Time:** 26–38 s for an image found at the first resolution (the model's 64 fragments take
about 25 s of it); 45–160 s, median about 110 s, when nothing is found and all three assumed
resolutions are tried. If your images are all Sentinel-2-like, `VISUAL_GSD_M=10` makes a miss
take about 40 s.

**Earlier findings that shaped the design.** Major TOM's embeddings alone put the right cell first
for only 30 % of these crops (reference season dominates); voting over many fragments and then
checking the best dozen cells geometrically is what lifts it to 70 % without wrong answers. Grid
alignment and the brightness offset of newer Sentinel-2 products made no measurable difference.

## What it can and cannot find

- **Only places in the pack.** An image of anywhere else gets at most an unconfirmed suggestion.
- **Scale.** Images of roughly 2.5–20 m per pixel (Sentinel-2, Landsat-like, coarse aerial
  mosaics), covering at least about 2.5 km. Drone photos and very high resolution crops (a
  WorldView-3 crop of 1536 px at 0.3 m covers 460 m, a fifth of one reference fragment) are out of
  reach of a 10 m reference.
- **Season and date.** Major TOM keeps one image per place, from any year 2016–2023 and any
  season. If that image shows snow, floods or construction that the query does not, the place can
  be missed: the Alps test site (reference: snowy November 2017) is not found in any season.
- **Look.** The search assumes true-colour imagery. False-colour, infrared and SAR images are not
  supported.
- **Rotation.** The check handles any rotation; the search is most reliable for north-up images.

## Time and memory

On a CPU the model takes about 0.4 s per fragment. With the defaults (64 fragments per assumed
resolution, three resolutions) an image takes about 30–40 s when it is found at the first
resolution and up to about 100 s when nothing is found (a passing check ends the search; further resolutions are tried only while nothing has passed). Each worker process loads the model
(1.2 GB) and the pack's index once, on its first visual job; keypoints of up to 128 reference
cells are kept in memory (about 200 MB). `VISUAL_THREADS=0` shares the CPUs among
`WORKER_CONCURRENCY` processes. The worker's task limit is 25 minutes.

## Reference packs

Built with the pack builder in `backend/visual_pack` (run in the backend container, which mounts
`./refdata` at `/refdata`):

```bash
# a circle of 40 km around Kochi
docker compose run --rm --no-deps backend python -m visual_pack build --out /refdata/kochi --area point:76.267,9.966,40
# a box (W,S,E,N), or polygons from a GeoJSON file; --area can be repeated
docker compose run --rm --no-deps backend python -m visual_pack build --out /refdata/uae --area bbox:51.5,22.6,56.4,26.1
# verify a pack (sizes and SHA-256 of every file, against its manifest)
docker compose run --rm --no-deps backend python -m visual_pack check /refdata/kochi
```

The builder downloads only the parts of Major TOM's Parquet files it needs (Core-S2L2A imagery and
Core-S2RGB-DINOv2 embeddings, both pinned to a dataset revision) into `--cache` (default
`<out>/../cache`, reusable between builds and resumable), adds `--distractors` embeddings from
elsewhere in the world (default 1,000,000) so search is tested against realistic competition, and
copies the DINOv2 weights into the pack. Set `VISUAL_PACK_PATH` to the pack folder and restart the
worker.

| Pack | Cells with imagery | Fragments | Size | Build |
|---|---|---|---|---|
| `testsites` (8 circles of 40 km around the test-set sites) | 547 | 13,615 + 1,000,000 distractors | 3.5 GB | 54 min (32 of them training the compressed index) |

Pack layout and format: `backend/app/services/visual/pack.py`. Data licences (Major TOM: CC-BY-SA
4.0, Copernicus Sentinel data; DINOv2: Apache 2.0) are recorded in each pack's `manifest.json`.
