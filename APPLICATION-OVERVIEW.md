# SatelliteImageClassifier: an overview for new team members

This document explains what the application does, how an image travels through it, and which
models and data sources it uses. For setup and day-to-day commands, see `README.md` (Docker) and
`RUN-NATIVE-WINDOWS.md` (running uvicorn and `npm run dev` on Windows). Detailed design notes are
in `docs/`.

---

## 1. What it does

People drop images into a shared network folder (or upload them in the web UI). For each image,
the application works out **where on Earth it is**: its outline on the ground (the "footprint"),
the countries it covers and how much of each, the state or province, and, when a geocoder is
available, the district, town and road. Results are shown in the web UI and served to other
applications through a REST API (the World Map app) and an event stream.

It accepts very different kinds of images:

| Kind of image | Example | How it is usually located |
|---|---|---|
| Map-projected satellite or aerial images | Sentinel-2 GeoTIFF, JPEG + world file | Read from the file's georeferencing (exact) |
| Raw satellite scenes | WorldView-3 NITF with an RPC sensor model | Sensor model projected onto the ground |
| Drone photos | DJI / Autel JPEG with camera pose in XMP | Camera model projected onto the ground |
| Phone or camera photos | JPEG with EXIF GPS | The GPS point |
| Screenshots of maps | Google Maps / Google Earth screenshot | Text read by OCR, then geocoded |
| Images with no metadata at all | A satellite image saved as a plain JPEG | Visual matching against reference imagery |

When it is not sure, it does not guess silently: the image goes to **review**, with its best
suggestion on the map, and a person confirms or corrects it.

---

## 2. The big picture

```
 shared folder ──► watcher ──┐
 (SMB / NFS)                 ├──► ingest ──► object storage (S3)
 web UI / API upload ────────┘    (check, hash,      │
                                   dedupe, queue) ──► Redis queue ──► Celery worker
                                                                         │
                                         ┌───────────────────────────────┘
                                         ▼
                              processing pipeline (section 3)
                         1. metadata  2. OCR  3. visual  4. review
                                         │
                                         ▼
                 database (SQLite or SQL Server): footprint, countries, address
                                         │
            ┌────────────────────────────┼──────────────────────────────┐
            ▼                            ▼                              ▼
   web UI (React)            REST API /api/v1 (FastAPI)       event stream (Redis Streams)
   map, review, upload       World Map app, API keys          image.detected / image.located
```

| Component | Technology | Role |
|---|---|---|
| Web UI | React, Vite, TypeScript, Leaflet | Dashboard, image list, map, review page, upload, users |
| API | FastAPI (Python), uvicorn / gunicorn | REST API, sign-in, signed preview/download links |
| Worker | Celery (Python) | Runs the processing pipeline for each image |
| Watcher | Python, watchdog | Watches the shared folder and ingests new files |
| Publisher | Python | Copies events from the database to Redis Streams for subscribers |
| Database | SQLite (default) or SQL Server, via SQLAlchemy + Alembic | Images, results, countries, users, events |
| Object storage | Any S3-compatible service (SeaweedFS in development) | The image files themselves |
| Queue | Redis | Hands images from ingest to the worker |
| Event broker | Redis Streams (separate Redis, password protected) | Notifies other applications |
| Sign-in | Active Directory over LDAP (OpenLDAP stands in during development) | Users and roles; API keys for applications |

Everything runs in Docker Compose. For development on Windows, the Python and Node processes can
also run natively while Redis, storage and LDAP stay in Docker (`RUN-NATIVE-WINDOWS.md`).

---

## 3. The workflow, step by step

### 3.1 Ingest

The watcher (or an upload) hands each new file to the same ingest code (`app/ingest/service.py`):

1. Check the extension and the file's magic bytes (it really is a TIFF, JPEG, NITF, ...).
2. Compute its SHA-256. Identical content already seen is recorded as a **duplicate** pointing to
   the original, and nothing more is done.
3. Store the file in object storage, together with georeferencing "sidecar" files delivered next
   to it (`.tfw`, `.prj`, `.RPB`, `.aux.xml`, ...).
4. Create the image record with status `detected`, emit an `image.detected` event, and put a job
   on the queue.

### 3.2 The pipeline

The worker runs three **location steps in order** (`app/services/pipeline.py`). Each step returns
zero or more candidate locations, each with a geometry and a **confidence between 0 and 1**. The
pipeline stops at the first candidate with confidence of at least 0.6
(`REVIEW_CONFIDENCE_THRESHOLD`); otherwise it keeps the best weak candidate and moves on.

```
image ─► Step 1: metadata ──confident?──yes──► result
              │ no
              ▼
         Step 2: OCR ───────confident?──yes──► result
              │ no
              ▼
         Step 3: visual ────confident?──yes──► result
              │ no
              ▼
         Step 4: review (best weak suggestion kept for a person to confirm)
```

**Step 1: metadata** (`app/services/metadata*.py`). Reads location information that the file
or its sidecars carry:

| Source | Confidence |
|---|---|
| Map georeferencing (GeoTIFF, JPEG 2000, world file + `.prj`, `.aux.xml`), rotated images included | 0.97 |
| RPC sensor model of a raw satellite scene (0.95 with an elevation model) | 0.90 |
| Ground control points | 0.85 |
| Drone camera pose (0.85 oblique, 0.7 if the view reaches the horizon) | 0.90 |
| EXIF GPS (a point: the camera's position) | 0.90 |
| World file without a coordinate system, assumed WGS84 | 0.50, so a person checks it |

The image outline is mapped to the ground point by point, so rotated images, raw sensor geometry
and oblique drone views get their true shape, not a bounding box.

**Step 2: OCR + geocoding** (`app/services/ocr.py`). For screenshots of maps:

1. Tesseract reads the text, at 0°, 90° and −90° so labels along roads are caught.
2. If the text contains coordinates (a Google Earth status bar, a map URL), they are used
   (confidence 0.8–0.9).
3. Otherwise the place names are looked up in OpenStreetMap (Nominatim). The result is where
   *different* labels agree within 5 km: 3 or more labels give 0.85, two give 0.75, one gives
   0.30–0.55 (review).
4. The footprint is the screenshot's estimated extent at an assumed map zoom (drawn dashed).

**Step 3: visual geolocation** (`app/services/visual/`). For images with no metadata and no
readable text, it compares the pixels with a **reference pack** of Sentinel-2 imagery of the
areas of interest (section 4.1 explains the models):

1. Decode the image; resample it to 10 m per pixel, trying assumed ground resolutions of 10, 20
   and 5 m because the real one is unknown.
2. Cut it into overlapping 224 × 224-pixel fragments (2.24 km on the ground each).
3. Turn each fragment into a 1024-number "fingerprint" with the DINOv2 model.
4. Find the most similar reference fingerprints in the pack with FAISS (top 50 per fragment).
5. Each fragment votes for the reference cells (about 10 × 10 km) its matches come from; the 12
   best-voted cells are shortlisted.
6. Check each shortlisted cell geometrically with SIFT feature matching and RANSAC. A passing
   check proves the match and gives the exact outline, rotation and true ground resolution.
7. Confidence grows with the number of agreeing features: 0.40 at 20, 0.90 at 100 or more. With no
   passing check, the most similar cell is kept as an unconfirmed suggestion (0.20, review).

**Step 4: review.** Images with no confident result have status `needs_review`. Operators open
the review page, see the suggestion (if any) on the map, and confirm it or click the right place.
A confirmed location is recorded with the person's name.

### 3.3 After a location is found

1. **Countries:** the footprint is intersected with the world's country borders (Natural Earth,
   built in). Each country gets a coverage fraction, measured on the ellipsoid. A point that falls
   just off a coast is given the nearest country within 25 km.
2. **Address:** state/province from the built-in borders (works offline); with a geocoder
   reachable, reverse geocoding adds district, town or village, road and postcode. The level of
   detail follows the precision of the location.
3. **Status:** `completed` if the confidence is at least 0.6 and a country was found, otherwise
   `needs_review`. Errors give `failed` with the message; **Reprocess** runs the pipeline again.
4. **Event:** a completed image produces an `image.located` event, written in the same database
   transaction as the result, so subscribers never miss one.

Every result also says **what it is based on** (`locationLabel`, e.g. "geotransform (EPSG:32640)",
"Koottala Rd, Edapalam Rd", "Visual match: 411 features agree with reference …") and keeps the
particulars in `locationDetails` (coordinate system, sensor angles, drone pose, visual reference).

### 3.4 Image statuses

```
detected ──► processing ──► completed      (confident location; image.located event)
                       ├──► needs_review ──► completed (a person confirms)
                       └──► failed         (error; can be reprocessed)
duplicate                                  (same content as an earlier image)
```

---

## 4. Models and data sources

**No model is trained by this project.** The application uses published, pre-trained models and
classic computer-vision algorithms, all running locally (no cloud AI service is called).

### 4.1 Machine-learning models

| Model | Used in | What it does here | Details |
|---|---|---|---|
| **DINOv2 ViT-L/14** ("dinov2-large", Meta AI) | Step 3, visual | Turns each 224 × 224 image fragment into a 1024-number embedding; similar-looking places get similar embeddings | Vision transformer, about 300 million parameters, trained self-supervised on 142 million images. Apache-2.0 licence. Runs on the CPU (about 0.4 s per fragment) or a GPU. The weights (1.2 GB) are inside the reference pack, so nothing is downloaded at run time. |
| **Tesseract 5 LSTM OCR** | Step 2, OCR | Reads text in screenshots | Neural-network text recogniser. Language data installed: English, Malayalam, Arabic (`OCR_LANGUAGES`). |

The embeddings of the reference imagery were not computed by us either: they come from the
**Major TOM** dataset (below), which computed them with the same DINOv2 model. Our code feeds
query images to DINOv2 exactly the way Major TOM did, so query and reference fingerprints are
comparable (checked: re-embedding Major TOM's own imagery reproduces its stored vectors with
cosine similarity 0.97–0.98).

### 4.2 Search and matching algorithms (not learned)

| Algorithm | Library | Used for |
|---|---|---|
| **FAISS** vector index: OPQ + IVF + product quantisation, with exact re-ranking | FAISS (Meta) | Searching about a million reference embeddings in milliseconds. The compressed codes stay in RAM (about 70 bytes per vector); the full vectors stay on disk. |
| **SIFT** keypoints with RootSIFT descriptors | OpenCV | Finding the same corners and textures in the query and the reference imagery |
| **RANSAC** fit of a similarity transform | OpenCV | Keeping only the feature matches that agree on one shift, rotation and scale; their number is the evidence for a visual match |
| **RPC sensor models** (rational polynomial coefficients) | GDAL | Projecting raw satellite scenes onto the ground |
| **Pinhole camera model** | own code (`metadata_drone.py`) | Projecting a drone photo's outline onto the ground from its position and gimbal angles |
| **Geodesic area and distance** | pyproj (WGS84 ellipsoid) | Country coverage, distances, footprint shapes |

### 4.3 Data sources

| Data | Source | Used for | Licence |
|---|---|---|---|
| Sentinel-2 L2A imagery (10 m, true colour) | **Major TOM Core-S2L2A** (ESA Φ-lab, Hugging Face) | Reference imagery in the visual pack | CC-BY-SA 4.0; contains modified Copernicus Sentinel data |
| DINOv2 embeddings of that imagery | **Major TOM Core-S2RGB-DINOv2** | Reference fingerprints in the visual pack | CC-BY-SA 4.0 |
| Country and province borders (1:10m) | **Natural Earth** | Countries, coverage, state/province names | Public domain |
| Place names and addresses | **OpenStreetMap via Nominatim** (public or self-hosted) | OCR place-name lookup, reverse geocoding | ODbL; optional, off in the air-gapped network unless self-hosted |

### 4.4 The reference pack

The visual step's knowledge of "what places look like" is a folder called a reference pack, built
on a machine with internet access by `python -m visual_pack build` and copied to the server. It
contains, for the chosen areas, the Sentinel-2 image of every Major TOM grid cell (about
10.7 × 10.7 km), the DINOv2 embeddings of all 2.24 km fragments, the FAISS index, the DINOv2
weights, and a manifest with checksums and data revisions. A pack also holds about a million
"distractor" embeddings from elsewhere in the world, so search is tested against realistic
competition.

The test pack (`refdata/testsites`) covers 40 km circles around the eight test-set sites: 547
cells, 13,615 fragments plus 1,000,000 distractors, 3.5 GB. **The visual step can only find places
inside its pack**; for real use, build a pack for your area of interest.

---

## 5. How well it works

Measured on the project's location test set (`docs/TESTSET.md`): 291 real and synthetic images
with known ground truth.

| Step | Result |
|---|---|
| Metadata | 289 of 291 pass. Map-projected images: exact (0.00 m). Raw WorldView-3 scenes: 1–2 m near nadir, 8–37 m at 16–43° off-nadir without an elevation model. Drone photos: 0.4–1.1 m with RTK GPS, 4–6 m with consumer GPS. |
| Visual (stripped images, no metadata) | Sentinel-2 crops: 16 of 23 placed, all within 2–16 m (median 5 m), about 30 s each on a CPU. The 7 misses are seasonal (snow) or very cloudy scenes, and they go to review. Images outside the pack's reach (drone photos, very high resolution crops): 0 of 18 wrongly placed. |

Known limits:
- OCR needs readable labels, and its footprint is an estimate (scale is assumed).
- The visual step works for imagery of roughly 2.5–20 m per pixel covering at least about 2.5 km,
  only inside its pack, and with one reference date per place, so a very different season can hide
  a place.
- Raw scenes in hilly terrain are more accurate with an elevation model (`METADATA_DEM_PATH`).

---

## 6. Users, roles and integration

* **Sign-in** with Active Directory accounts (LDAP), optionally automatic Windows sign-in through
  a reverse proxy. Roles come from AD groups or are granted in the app:

  | Role | Can |
  |---|---|
  | viewer | See everything (dashboard, images, map, review list, events) |
  | operator | Also upload, reprocess, confirm locations, rescan the folder |
  | admin | Also manage users and see the event broker status |

  A local `administrator` account exists for setup.
* **REST API** (`/api/v1`, interactive docs at `/docs`): images with their footprint, countries and
  address; filters by country, status and method; map layers per country; confirming a location.
  Other applications use API keys. Reference: `docs/API.md`.
* **Events**: `image.detected` and `image.located`, one Redis stream per subscribing application.
  Reference: `docs/EVENTS.md`.

---

## 7. Where things are in the code

| Path | What |
|---|---|
| `backend/app/ingest/` | Ingest: checks, hashing, duplicates, storage, queueing |
| `backend/app/watcher/` | Shared-folder watcher |
| `backend/app/worker.py`, `backend/app/services/pipeline.py` | Celery task and the pipeline (step order, decision) |
| `backend/app/services/metadata.py`, `metadata_raster.py`, `metadata_drone.py` | Step 1 |
| `backend/app/services/ocr.py`, `ocr_engine.py`, `coordinates.py`, `geocoder.py` | Step 2 |
| `backend/app/services/visual/` | Step 3: `matcher.py` (algorithm), `embed.py` (DINOv2), `pack.py` (FAISS pack), `retrieve.py` (voting), `verify.py` (SIFT check), `step.py` (confidence, result) |
| `backend/app/services/country_lookup.py`, `borders.py`, `address.py` | Countries and addresses |
| `backend/app/api/`, `backend/app/auth/` | REST API, sign-in, roles, API keys |
| `backend/app/events/` | Event outbox and publisher |
| `backend/visual_pack/` | Reference-pack builder (run with internet access) |
| `backend/testset/` | Location test set: build and evaluate |
| `backend/tests/` | Unit tests (`pytest`, about 240 tests) |
| `frontend/src/` | Web UI |
| `docs/` | `LOCATION.md` (step 1), `VISUAL.md` (step 3), `TESTSET.md`, `API.md`, `EVENTS.md`, `AUTH.md` |

---

## 8. Glossary

| Term | Meaning |
|---|---|
| Footprint | The image's outline on the ground, as a polygon in longitude/latitude (WGS84) |
| Georeferencing | Information in or next to a file that ties its pixels to map coordinates |
| Ground resolution (GSD) | How many metres of ground one pixel covers |
| RPC | Rational polynomial coefficients: a raw satellite scene's sensor model |
| Off-nadir | How far from straight down a satellite was looking |
| DEM | Digital elevation model: ground heights, used to project raw scenes accurately |
| Embedding / fingerprint | A list of numbers (here 1024) describing what an image fragment looks like |
| Reference pack | The folder of reference imagery, embeddings, index and model used by the visual step |
| Distractors | Embeddings from elsewhere in the world, added to a pack to make search realistic |
| Inliers | Feature matches that agree on one geometric transform; the evidence for a visual match |
| Confidence | 0–1 score of a result; at least 0.6 (with a country) means completed, below means review |
