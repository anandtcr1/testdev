# SatelliteImageClassifier

SatelliteImageClassifier works out which country or countries a satellite image covers.
Users copy images into a shared network folder; the service picks them up automatically, locates them, and publishes the results through a REST API, which the World Map app uses, and through a web UI.
Manual upload is available as a secondary route.

```
 shared folder ──► watcher ─┐                         ┌─► database: SQLite, or SQL Server
 (SMB/NFS share)            ├─► ingest ─► S3 storage  │
 web UI / API upload ───────┘   (hash, dedupe,        │
                                 store, queue) ─► Redis ─► Celery worker ─► pipeline
                                                                1. metadata (GDAL: GeoTIFF/JP2/NITF, RPC, world files;
                                                                   drone camera pose; EXIF GPS)
                                                                2. OCR + geocoding (Tesseract, Nominatim)
                                                                3. visual search (DINOv2 + FAISS reference pack,
                                                                   OpenCV check)
                                                                4. low confidence → needs_review
 React UI / World Map app ◄── FastAPI /api/v1 ◄───────────────────┘
```

| Service | What it does |
|---|---|
| `frontend` | React + Vite UI (dev server in dev; Nginx serving the build in prod, which also proxies `/api`) |
| `backend` | FastAPI (uvicorn `--reload` in dev; gunicorn with uvicorn workers in prod) |
| `worker` | Celery worker running the processing pipeline |
| `watcher` | Folder watcher (`python -m app.watcher`) |
| `migrate` | One-shot job: Alembic migrations, creates the local `administrator`, then loads the Natural Earth country boundaries on first start |
| `redis` | Celery broker |
| `eventbus` | Message broker for other applications (Redis Streams, persistent). See [Events](#events-to-other-applications). |
| `openldap` | Development only: a small directory standing in for Active Directory |
| `publisher` | Copies events from the database to the eventbus streams (`python -m app.events`) |
| `storage` | S3-compatible object storage (see [Object storage](#object-storage)) |

`backend`, `worker`, `watcher` and `migrate` all use one image (`satellite-image-classifier-backend`), built on `ghcr.io/osgeo/gdal:ubuntu-small-3.10.3`.
The database is a **SQLite** file in the `app_data` volume, shared by these services. **SQL Server** is the alternative: see [Database](#database).

---

## Quick start (development)

Requirements: Docker with Compose v2, and internet access on the first start (Docker images, plus about 5 MB of Natural Earth data).

```bash
cp .env.example .env          # defaults work for local development
docker compose up --build     # first start: builds images, migrates the DB, loads 258 countries
```

| URL | What |
|---|---|
| http://localhost:5173 | Web UI |
| http://localhost:8080/docs | API docs (Swagger) |
| http://localhost:8080/api/v1/health | Health check |

Source code is mounted into the containers. The API, worker and watcher restart on Python changes, and Vite hot-reloads the UI.
If a host port is already in use, change `API_PORT`, `FRONTEND_PORT`, `DB_PORT` or `STORAGE_PORT` in `.env`.

### Try it: copy files into `./watch`

`./watch` stands in for the shared folder in development. Generate some sample images and copy them in:

```bash
mkdir -p samples   # create it first, or Docker creates it owned by root
docker compose run --rm --no-deps -v "$PWD/samples:/out" backend python scripts/make_samples.py /out

mkdir -p watch/2026/12
cp samples/uae_oman_border.tif samples/dubai_utm.tif watch/2026/12/
cp samples/hatta_border.jp2 samples/dubai_photo.jpg samples/screenshot.png watch/
cp samples/dubai_utm.tif watch/dubai_copy.tif        # same content: becomes a "duplicate"
```

Within about 15 seconds (5 s polling plus 10 s stability wait), the dashboard and Results page show:

| File | Expected result |
|---|---|
| `uae_oman_border.tif` | completed · metadata · AE ≈ 64 %, OM ≈ 36 % |
| `hatta_border.jp2` | completed · metadata · AE ≈ 73 %, OM ≈ 27 % |
| `dubai_utm.tif` (UTM 40N) | completed · metadata · AE ≈ 76 % (the rest is sea) |
| `dubai_photo.jpg` | completed · exif · AE 100 % |
| `screenshot.png` | needs_review: open **Needs review**, click the map, then **Confirm location** |
| `dubai_copy.tif` | duplicate (not processed again) |

Things to try:
- Copy a large file slowly: it stays "waiting to be stable" until the copy finishes.
- Name a file `x.tif.part` or `~$x.tif`: it is ignored.
- Click **Rescan now** on the dashboard.
- Restart the watcher (`docker compose restart watcher`): nothing is queued twice.

Follow the logs with `docker compose logs -f watcher worker`.

### Run the tests

```bash
docker compose up -d redis openldap                      # tests use Redis; the LDAP tests use openldap
docker compose run --rm --no-deps backend test           # = pytest on a temporary SQLite database (add -k, -x, -v)
docker compose run --rm frontend npm run typecheck       # strict TypeScript check of the UI
```

What the backend tests cover:
- Metadata extraction: GeoTIFF in WGS84 and UTM, rotated (non-north-up) rasters, GCPs, world files with and without `.prj`, `.aux.xml`, RPC sensor models (embedded, `.RPB`, `_RPC.TXT`, NITF, on a DEM), drone camera footprints (checked against an independently built camera model), JPEG/PNG EXIF.
- Sidecar files through the watcher (copied, stored, moved and renamed with their image) and through upload.
- Country and state lookup, including a footprint crossing the UAE/Oman border.
- Login: local administrator, Active Directory users (a fake directory, plus the real LDAP client against `openldap`), roles from groups and grants, sessions, password lockout, API keys, automatic Windows sign-in.
- The watcher: stability check while a file is still being written, ignoring temp files, duplicates, rescans finding files that already existed, restart safety, the folder disappearing and coming back, and the move action.
- Every API endpoint, including upload.

Test images are generated in code; there are no binary fixtures.

The metadata step is also measured against ground truth on real data (WorldView-3 raw scenes, Sentinel-2, drone photos with surveyed GCPs): the location test set, [docs/TESTSET.md](docs/TESTSET.md).

The same tests run on SQL Server or PostgreSQL with `TEST_DATABASE_URL` (the database is created if missing):
```bash
docker compose --profile mssql up -d mssql
docker compose run --rm --no-deps -e 'TEST_DATABASE_URL=mssql+pyodbc://sa:Dev-Passw0rd!@mssql/sic_test?driver=ODBC+Driver+18+for+SQL+Server&TrustServerCertificate=yes' backend test
```

### Reset everything

```bash
docker compose down -v      # removes the containers and the database/storage volumes (./watch is left alone)
```

---

## Configuration

All configuration comes from `.env` (copy it from `.env.example`; never commit `.env`).

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | SQLite file `/var/lib/sic/sic.db` | The database. See [Database](#database). |
| `WATCH_FOLDER` | `/data/watch` | Folder watched **inside the container**. The host folder or share is mounted here. |
| `WATCH_HOST_PATH` | `./watch` | Host path mounted at `WATCH_FOLDER` |
| `WATCH_MOUNT_MODE` | `rw` (dev) | `ro` or `rw`. Use `ro` unless `POST_PROCESS_ACTION=move`. |
| `WATCH_EXTENSIONS` | `.tif,.tiff,.jp2,.ntf,.nitf,.jpg,.jpeg,.png` | Image types to pick up. Uploads use the same list. Georeferencing sidecar files (`.tfw`, `.prj`, `.RPB`, ...) are picked up with their image, not listed here: see [docs/LOCATION.md](docs/LOCATION.md). |
| `WATCH_MODE` | `polling` | `polling` works on SMB/CIFS/NFS. `events` uses inotify and only works reliably on local disks. |
| `POLLING_INTERVAL_SECONDS` | `5` | How often the polling observer checks the folder |
| `RESCAN_INTERVAL_SECONDS` | `300` | Periodic full rescan, the safety net for missed events |
| `FILE_STABLE_SECONDS` | `10` | How long a file's size and mtime must stay unchanged before it is processed |
| `POST_PROCESS_ACTION` | `leave` | `leave`, or `move` to put files into `PROCESSED_FOLDER` / `FAILED_FOLDER` |
| `PROCESSED_FOLDER`, `FAILED_FOLDER` | `/data/watch/_processed`, `/data/watch/_failed` | Destinations for `move`. They may live inside the watched folder; they are never scanned. |
| `WATCHER_RETRY_MAX_SECONDS` | `60` | Maximum backoff while the share is unavailable |
| `REVIEW_CONFIDENCE_THRESHOLD` | `0.6` | Results below this get status `needs_review` |
| `METADATA_DEM_PATH` | empty | Elevation model (GDAL raster, ellipsoidal heights) for raw satellite scenes with RPC models. Empty: the scene's mean height. |
| `DRONE_MAX_RANGE_M` | `2000` | Drone photos: an oblique view is cut off this far from the camera |
| `CORS_ORIGINS` | `http://localhost:5173,…` | Comma-separated origins, **including the World Map app's** |
| `MAX_UPLOAD_MB` | `2048` | Upload size limit. Also adjust `client_max_body_size` in `frontend/nginx.conf`. |
| `OCR_ENABLED`, `OCR_LANGUAGES` | `true`, `eng` | Step 2 on/off and Tesseract languages (`eng`, `mal`, `ara` installed; e.g. `eng+mal`) |
| `OCR_SCREENSHOT_ZOOM` | `17` | Map zoom assumed for screenshots located by place names; sets the size of the estimated footprint. `0` stores only a point. |
| `GEOCODER_ENABLED`, `GEOCODER_URL` | `true`, public Nominatim | Place-name lookup. **Place names read from images are sent to this service**; see [Geocoding](#step-2-ocr-and-geocoding). |
| `GEOCODER_COUNTRY_CODES` | (empty) | Restrict matches to some countries, e.g. `in,ae`. Fewer wrong matches. |
| `GEOCODER_REVERSE_ENABLED` | `true` | Look up the address (district, village, road, postcode) of every located image through `GEOCODER_URL`. Sends **coordinates** to that service. |
| `GEOCODER_LANGUAGE` | `en` | Preferred language of place names |
| `GEOCODER_MIN_INTERVAL_SECONDS`, `GEOCODER_MAX_QUERIES` | `1.0`, `12` | Rate limit (public Nominatim: 1/s) and lookups per image |
| `VISUAL_PACK_PATH` | (empty: step off) | Reference pack folder for the visual step, e.g. `/refdata/testsites`. See [docs/VISUAL.md](docs/VISUAL.md). |
| `VISUAL_GSD_M` | `10,20,5` | Ground resolutions (m per pixel) assumed for images of unknown scale, tried in order |
| `VISUAL_MAX_FRAGMENTS`, `VISUAL_VERIFY_CELLS`, `VISUAL_MIN_INLIERS` | `64`, `12`, `20` | Fragments embedded per resolution (~0.4 s each on a CPU), reference cells checked, agreeing matches for a checked match |
| `VISUAL_THREADS`, `VISUAL_ENABLED`, `VISUAL_MAX_SIDE` | `0`, `true`, `4096` | Model threads per worker process (0: CPUs / `WORKER_CONCURRENCY`); step on/off; larger images are read reduced |
| `MAP_TILE_URL`, `MAP_TILE_ATTRIBUTION` | public OpenStreetMap | Base map in the UI. Loaded by the **browser**, so use a URL users can reach. See [Air-gapped networks](#air-gapped-networks). |
| `MAP_SATELLITE_URL` | Esri World Imagery | Optional "Satellite" layer. Empty hides it. |
| `MAP_MAX_ZOOM` | `19` | Highest zoom your tile server provides |
| `S3_*` | | Object storage endpoint, keys and bucket |
| `API_WORKERS`, `WORKER_CONCURRENCY` | `4`, `2` | gunicorn workers and Celery concurrency |
| `AUTH_ENABLED`, `SECRET_KEY` | `true` in `.env.example` | Login on/off, and the key signing sessions and links. See [docs/AUTH.md](docs/AUTH.md). |
| `LDAP_*`, `SIC_GROUP_*` | dev `openldap` | Active Directory connection and the groups giving roles |
| `SIC_ADMIN_USERNAME`, `SIC_ADMIN_PASSWORD` | `administrator`, `123456` | Local administrator, created on first start. Change the password in the app. |
| `SSO_TRUSTED_PROXIES` | (empty) | Automatic Windows sign-in through a reverse proxy |

---

## Production

```bash
cp .env.example .env
#   1. set SECRET_KEY, S3_SECRET_KEY, EVENTBUS_PASSWORD and the LDAP_* values for your AD (docs/AUTH.md)
#   2. set WATCH_HOST_PATH to the mounted share (see below) and WATCH_MOUNT_MODE=ro
#   3. add the World Map app's origin to CORS_ORIGINS
docker compose -f docker-compose.prod.yml up -d --build
```

- The UI and API are served by Nginx on `HTTP_PORT` (default 8088): `http://server:8088/`, `http://server:8088/api/v1/…` and `http://server:8088/docs`.
- The backend runs gunicorn with `API_WORKERS` uvicorn workers. Source code is not mounted, and logs are rotated.
- Only Nginx publishes a port (and the event broker, for subscribers). Redis and storage stay on the internal Docker network; the SQLite database is the `app_data` volume.
- **Back up the SQLite database** while it runs (a consistent copy, safe with the services writing):
  `docker compose -f docker-compose.prod.yml exec backend python -c "import sqlite3; sqlite3.connect('/var/lib/sic/sic.db').backup(sqlite3.connect('/var/lib/sic/backup.db'))"`,
  then copy `backup.db` out of the volume. With SQL Server, use its normal backups.
- Run more pipeline workers with `docker compose -f docker-compose.prod.yml up -d --scale worker=3`. Run **only one watcher**.

### Connecting the real shared folder

The watcher reads the share at `/data/watch` inside its container. There are two ways to put the share there.

#### Option A (recommended): mount the share on the host, then bind-mount it

**SMB/CIFS share** (Windows file server or NAS). Install `cifs-utils` and add a line to `/etc/fstab`:

```fstab
//fileserver/satellite  /mnt/satellite-share  cifs  credentials=/etc/smb-satellite.cred,uid=1000,gid=1000,iso8601,vers=3.0,_netdev,nofail  0  0
```

```bash
sudo mkdir -p /mnt/satellite-share
printf 'username=svc_satellite\npassword=…\ndomain=CORP\n' | sudo tee /etc/smb-satellite.cred && sudo chmod 600 /etc/smb-satellite.cred
sudo mount /mnt/satellite-share
```

**NFS export:**

```fstab
nas.example.com:/exports/satellite  /mnt/satellite-share  nfs  ro,_netdev,nofail,hard,timeo=600  0  0
```

Then, in `.env`:

```env
WATCH_HOST_PATH=/mnt/satellite-share
WATCH_MOUNT_MODE=ro          # rw only if POST_PROCESS_ACTION=move
WATCH_MODE=polling           # network shares do not deliver inotify events reliably
```

The containers run as UID/GID 1000. That is why the CIFS options above include `uid=1000,gid=1000`. For NFS, make sure UID 1000 can read the files, and also write them if you use `move`.

#### Option B: let Docker mount the share (CIFS/NFS named volume)

Docker mounts the share itself, so nothing needs configuring on the host apart from `cifs-utils` for CIFS. In `docker-compose.prod.yml`, replace the watcher's volume line with `- satellite_share:/data/watch` and declare the volume:

```yaml
volumes:
  satellite_share:
    driver: local
    driver_opts:
      type: cifs
      device: "//fileserver/satellite"
      o: "username=svc_satellite,password=${SHARE_PASSWORD},domain=CORP,uid=1000,gid=1000,vers=3.0,ro"
  # NFS alternative:
  # satellite_share:
  #   driver: local
  #   driver_opts:
  #     type: nfs
  #     device: ":/exports/satellite"
  #     o: "addr=nas.example.com,nfsvers=4,ro"
```

Use `rw` in place of `ro` in `o:` if you use `move`. Docker mounts the volume when the container starts. With Option A, the host's `nofail` and `_netdev` options handle the share being unavailable at boot more gracefully.

#### Read-only or read-write?

| `POST_PROCESS_ACTION` | Mount | Behaviour |
|---|---|---|
| `leave` (default) | **read-only** | Files stay where users put them. The watcher remembers every path it has processed (with size and mtime), so nothing is processed twice. |
| `move` | **read-write** | Once processed, a file moves to `PROCESSED_FOLDER` (or `FAILED_FOLDER` if processing failed), keeping its subfolder path. Empty source folders are left in place. Switching an existing installation to `move` also moves files that were processed earlier. |

Every file is copied into object storage before processing, so results, previews and downloads keep working even if the share goes away or the files are moved.

#### What happens when the share disconnects

The watcher logs the error and reports `available: false` with `lastError`; the dashboard shows the folder as "offline".
It retries with exponential backoff (up to `WATCHER_RETRY_MAX_SECONDS`) and never crashes.
When the share is back, it does a full rescan straight away.
An unmounted mountpoint looks like an empty folder to the watcher. That is harmless (nothing gets deleted), but files won't be detected until the share is remounted.

#### Large shares

Polling and rescans `stat` every file.
For shares with hundreds of thousands of files, increase `POLLING_INTERVAL_SECONDS` (e.g. 30) and `RESCAN_INTERVAL_SECONDS` (e.g. 900), or use `move` so the watched folder stays small.

## Deploying without Docker

Docker only packages the processes; the code doesn't depend on it. The frontend becomes a folder of static files, and the backend runs as normal Python services.

> Ready-made install scripts and service files for this are not in the repository yet. This section describes what is needed.

### What runs where

| Part | Without Docker | Needs |
|---|---|---|
| **Frontend** | `npm run build` in `frontend/` gives a `dist/` folder of static files | Any web server: Nginx, Apache or IIS. Node is needed only on the build machine. |
| **API** | `gunicorn app.main:app -c gunicorn.conf.py` (uvicorn workers) | Python 3.12 virtual environment with `backend/requirements.txt` |
| **Worker** (processing pipeline) | `celery -A app.worker worker --concurrency=2` | Same virtual environment, plus system **GDAL** (rasterio built against it) and **Tesseract** with the `eng`, `mal` and `ara` language data |
| **Watcher** | `python -m app.watcher` | Same virtual environment; the shared folder mounted on that server. Run only one. |
| **Publisher** (events) | `python -m app.events` | Same virtual environment |
| **Database** | A **SQLite** file, or a database on **SQL Server** | SQLite: nothing to install, but all four Python services must run on the same server. SQL Server: Microsoft ODBC Driver 18 on the backend server. See [Database](#database). |
| **Redis** | Job queue and event broker | One Redis install, saved to disk (`appendonly yes`), is enough: database 0 for jobs (`REDIS_URL`), database 1 for events (`EVENTBUS_URL`) |
| **File storage** | Any S3-compatible service | Existing S3, MinIO or Ceph, or the SeaweedFS binary (`S3_*` settings) |
| **Login** | Built into the API | Network access from the API server to the domain controllers (LDAPS, port 636). See [docs/AUTH.md](docs/AUTH.md). |

The four Python services (API, worker, watcher, publisher) run from `backend/` with one shared `.env`. Run them as services, so they start on boot and restart on failure: systemd units on Linux.

The steps the `migrate` container does become one command per release, run from `backend/`:

```bash
alembic upgrade head                        # database migrations (creates the SQLite file if needed)
python -m app.auth.manage ensure-admin      # the local administrator (first time only)
python ../db/init/load_countries.py         # country and state borders (first time only)
```

`load_countries.py` uses GDAL's Python bindings (`from osgeo import ogr`). Install them with the system GDAL (Ubuntu: `python3-gdal`), and create the virtual environment with `--system-site-packages` so it can see them. This is how the Docker image does it.

On the server, use addresses instead of Docker service names in `.env`, for example:
- `DATABASE_URL=sqlite:////var/lib/sic/sic.db` (or SQL Server, see [Database](#database))
- `REDIS_URL=redis://localhost:6379/0`
- `EVENTBUS_URL=redis://:...@localhost:6379/1`
- `S3_ENDPOINT_URL=...`

Also set:
- `WATCH_FOLDER` to the share's mount point;
- `SUBSCRIBERS_FILE` and `API_CLIENTS_FILE` to the paths of `config/subscribers.toml` and `config/api_clients.toml`.

### Connecting frontend and backend

- **Same address (recommended):** the web server serves `dist/` and forwards `/api/` (and `/docs`, `/openapi.json`) to the API. All other paths return `index.html`. There are no cross-origin issues. `frontend/nginx.conf` is a working example.
- **Different addresses:** build the frontend with `VITE_API_BASE_URL=https://api.corp.example.com npm run build`, and add the frontend's address to `CORS_ORIGINS`. The session cookie only travels between addresses of the **same site**, e.g. `satellite.corp.example.com` and `api.corp.example.com`. Unrelated domains don't work.

### Linux or Windows servers

**Linux (Ubuntu 24.04 or RHEL 9): recommended.** Everything installs from standard packages: GDAL, Tesseract and Redis, plus Microsoft's ODBC driver if you use SQL Server. The shared folder is mounted with CIFS using a service account.

**Windows Server: possible, but each piece has a catch.**
- **GDAL and rasterio:** need Conda or OSGeo4W, not plain pip.
- **Celery:** no longer officially supports Windows; run the worker with `--pool=solo`.
- **Redis:** has no native Windows build. You'd need Memurai (commercial) or WSL.
- **Shared folder:** the watcher can read a UNC path directly.

A common split: **IIS serves the frontend** (static files, with URL Rewrite and ARR for the `/api` proxy rule), and **the backend runs on a Linux VM**. IIS can then also provide [automatic Windows sign-in](docs/AUTH.md#automatic-windows-sign-in).

## Database

`DATABASE_URL` picks the database. The schema and the code are the same for all of them; the borders and map calculations run in Python, so no spatial database extension is needed.

| Database | `DATABASE_URL` | When |
|---|---|---|
| **SQLite** (default) | `sqlite:////var/lib/sic/sic.db` (four slashes: an absolute path) | One server runs the API, worker, watcher and publisher. Nothing to install or administer. |
| **SQL Server** 2019 or later | `mssql+pyodbc://sic_app:<password>@sqlserver.corp.example.com/SatelliteImages?driver=ODBC+Driver+18+for+SQL+Server` | The backend services run on several servers, or your organisation wants the data on its SQL Server (backups, monitoring). |
| PostgreSQL (also works) | `postgresql+psycopg://sic:<password>@dbhost:5432/satellite_image_classifier` | An existing PostgreSQL server |

**SQLite:**
- The file must be on a **local disk** of the server that runs all backend services, never on a network share: SQLite's locking isn't reliable over SMB/NFS.
- The services share it safely: write-ahead logging, and up to 30 s waiting for a busy write lock.
- Back it up while it runs with Python's backup API (see [Production](#production)), or stop the services and copy the file.

**SQL Server:**
1. The DBA creates an empty database (e.g. `SatelliteImages`) and a login that owns it (`db_owner`, so migrations can create tables).
2. Install **Microsoft ODBC Driver 18** on the backend server(s). The Docker image includes it; build with `--build-arg MSSQL_ODBC=false` where packages.microsoft.com is blocked.
3. Set `DATABASE_URL`, then run the per-release commands (`alembic upgrade head`, ...).
- **Options in the URL:** add `&TrustServerCertificate=yes` if the SQL Server certificate isn't from a trusted CA, and `&Encrypt=no` only on a trusted network. On a Windows server, `&Trusted_Connection=yes` (without user and password) signs in as the service's Windows account.

There is no automatic copy between databases. Changing database means starting with an empty one; the watcher then picks up the files in the folder again.

---

## Air-gapped networks

Out of the box, these parts reach the internet. Each can point at an internal service instead:

| Part | Default (online) | Air-gapped setting |
|---|---|---|
| Base map in the UI | `tile.openstreetmap.org` | `MAP_TILE_URL` = your internal OSM tile server, e.g. `http://osm-tiles.internal/tile/{z}/{x}/{y}.png` |
| Satellite layer in the UI | Esri World Imagery | `MAP_SATELLITE_URL=` (empty hides it), or internal imagery tiles |
| Place-name geocoding (OCR step) and address lookup | public Nominatim | `GEOCODER_URL` = internal Nominatim (and `GEOCODER_MIN_INTERVAL_SECONDS=0`), or `GEOCODER_ENABLED=false`. Without it, addresses stop at state and country. |
| Country and state borders (first `migrate` run) | downloads Natural Earth | copy `ne_10m_admin_0_countries.zip` and `ne_10m_admin_1_states_provinces.zip` into `db/init/data/` first |
| Building the Docker images | Docker Hub, PyPI, npm, Ubuntu apt, packages.microsoft.com (SQL Server driver) | build on a connected machine, then `docker save` / `docker load` the images |

The map settings are read by the API at runtime (`GET /api/v1/config/map`), so changing them needs only `docker compose up -d backend` and a browser reload. No frontend rebuild is needed.
Tile URLs use Leaflet's placeholders `{z}`, `{x}`, `{y}` (and optionally `{s}`). The URL is requested by each user's browser, not by the server: it must resolve and be reachable from users' machines.

To move images into an offline network:

```bash
# on a connected machine
docker compose -f docker-compose.prod.yml build
docker compose -f docker-compose.prod.yml pull redis eventbus storage
docker save -o sic-images.tar satellite-image-classifier-backend:latest satellite-image-classifier-frontend:latest \
  redis:7-alpine chrislusf/seaweedfs:4.56
# on the offline server (with the repo checkout and .env)
docker load -i sic-images.tar
docker compose -f docker-compose.prod.yml up -d --no-build
```

Check the image tags in `docker-compose.prod.yml` before saving; the list above must match them.

---

## Object storage

The code talks to storage only through boto3 and the S3 API, so any S3-compatible service works.
To switch, change `S3_ENDPOINT_URL`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION` and `S3_BUCKET`.
For AWS S3, leave `S3_ENDPOINT_URL` empty and remove the `storage` service.

> **Note on MinIO:** the original plan used MinIO. MinIO's open-source server has since been archived: no community Docker images or binaries are published any more, and there are no security fixes.
> The bundled `storage` service therefore runs [SeaweedFS](https://github.com/seaweedfs/seaweedfs) (Apache-2.0, actively maintained) in its single-container `mini` mode, with the S3 API on port 8333.
> If your organisation runs MinIO (or Ceph, Garage, …) somewhere, point the `S3_*` variables at it.

Stored objects are content-addressed (`images/ab/<sha256>.<ext>`), so duplicates share a single object. PNG previews are cached under `previews/`.

---

## How the pipeline works

1. **Ingest** (watcher and upload share the same code: `app/ingest/service.py`):
   1. Check the extension and the file's magic bytes.
   2. Compute the SHA-256.
   3. If the same content already exists, record the image as a `duplicate` that points to the original, and stop.
   4. Otherwise store the file in S3, insert the `images` row (`detected`), and queue the Celery task.
2. **Step 1, metadata** (`app/services/metadata.py`); details and accuracy in [docs/LOCATION.md](docs/LOCATION.md):
   - **Rasters** (`metadata_raster.py`): map georeferencing from GeoTIFF/JP2, a world file with `.prj`, or `.aux.xml`, rotated rasters included (confidence 0.97); RPC sensor models of raw satellite scenes, from the file (TIFF, NITF) or `.RPB`/`_RPC.TXT` next to it (0.9; 0.95 on a DEM), black tile padding at the scene's edges left out; GCPs (0.85); a world file with no coordinate system, assumed WGS84 if in degrees (0.5, so a person confirms it). The outline is mapped pixel by pixel to WGS84, giving the footprint polygon.
   - **Drone photos** (`metadata_drone.py`): the camera pose in DJI-style XMP (GPS, height above take-off, gimbal yaw/pitch/roll, focal length) gives the footprint on the ground (0.9 looking down, 0.85 oblique, 0.7 when the view reaches the horizon).
   - **Other JPEG/PNG**: the EXIF GPS position becomes a point (confidence 0.9). This is the *camera* position, not a footprint.
3. **Step 2, OCR** (`ocr.py`): reads the text in the image and locates it. See [below](#step-2-ocr-and-geocoding).
4. **Step 3, visual** (`app/services/visual/`); details and accuracy in [docs/VISUAL.md](docs/VISUAL.md). The image is compared with a **reference pack** (Sentinel-2 imagery and DINOv2 embeddings of the areas it covers, built with `python -m visual_pack build` and set with `VISUAL_PACK_PATH`). Its fragments are searched in the pack, the best-voted reference cells are checked with SIFT feature matching, and a passing check gives the outline, rotation and ground resolution (confidence 0.4–0.9 with the number of agreeing matches). Without a passing check, the most similar cell is kept as an unconfirmed suggestion (0.2). Off when `VISUAL_PACK_PATH` is empty.
5. **Country lookup** (`country_lookup.py`):
   - A polygon is intersected with the Natural Earth admin-0 (1:10m) countries. Each process keeps them in memory with a spatial index (`borders.py`), so this works the same on every database. `coverage` is the intersection area divided by the footprint area, both measured on the WGS84 ellipsoid (m², pyproj).
   - A point gets the country containing it, or the nearest country within 25 km for coastal photos.
6. **Decision:** confidence of at least `REVIEW_CONFIDENCE_THRESHOLD`, plus a country found, gives `completed`. Anything else gives `needs_review`, and the best weak candidate is kept as a suggestion.
7. **Errors:** any exception marks the image `failed`, with `error_message` set. **Reprocess** runs the pipeline again.

Every result also gets a `locationLabel` saying what the location is based on, for example "geotransform (EPSG:32640)", "EXIF GPS position", "Koottala Rd, Edapalam Rd" or "Confirmed by a user", and `locationDetails` with the particulars (georeferencing type, source CRS, sensor off-nadir angle and cloud cover, drone camera pose).

### Step 2: OCR and geocoding

For screenshots (e.g. from Google Maps or Google Earth) that carry no metadata:

1. **Read the text** with Tesseract (`ocr_engine.py`). The image is greyscaled, upscaled if small, and read in sparse-text mode at 0°, 90° and -90°, so labels running along roads are caught too.
2. **Coordinates first** (`coordinates.py`): if the text contains coordinates, such as a Google Earth status bar (`25°11'52"N 55°16'26"E`), a decimal pair, or a map URL (`@10.534,76.305`), they are used directly (confidence 0.8–0.9).
3. **Otherwise, place names** (`geocoder.py`):
   - OCR lines are cleaned: interface text like "Google Maps" or "Layers" and OCR garbage are dropped, and common slips are fixed ("Edapalam Ra" becomes "Edapalam Rd").
   - The labels are looked up in OpenStreetMap through Nominatim. Road names go first, because roads are well mapped while small businesses often aren't.
4. **Consensus:** the result is the spot where *different* labels land within 5 km of each other.

   | Agreement | Confidence | Result |
   |---|---|---|
   | 3 or more labels | 0.85 | completed |
   | 2 labels | 0.75 | completed |
   | 1 label, plus a partial match from another | 0.55 | needs_review, with the suggestion on the map |
   | 1 label | 0.30–0.45 | needs_review, with the suggestion on the map |

   Example: a Google Maps screenshot of Koottala, Kerala. "Koottala Rd" and "Edapalam Rd" both resolve near Thrissur, so the result is completed, India, 75 %.
5. **Estimated extent:** a screenshot shows an area, so the footprint is a rectangle: the image size in pixels times the ground resolution of a web map at `OCR_SCREENSHOT_ZOOM` (default 17, about 1.2 m per pixel at the equator). It is placed so the matched labels sit where they appear in the image. The UI draws it dashed.
   **It is approximate.** No scale bar is read, so the scale is assumed. The position is only as good as the geocoded places, typically within 1–2 km: OpenStreetMap places a road at one point along it, and two labels can match places a few kilometres apart. If your screenshots are usually more zoomed in (individual houses visible), set `OCR_SCREENSHOT_ZOOM=18`. Set it to `0` to store only the point. Coordinates read from an image are always stored as a point.

**Privacy:** by default, place names read from images are sent to the **public** OpenStreetMap Nominatim service (only the text, never the image). Its [usage policy](https://operations.osmfoundation.org/policies/nominatim/) allows about 1 request per second. The service respects that limit across all workers, and caches results in Redis for 30 days.
For production, or if image content must not leave your network, [self-host Nominatim](https://nominatim.org/release-docs/latest/admin/Installation/) and set `GEOCODER_URL`, or set `GEOCODER_ENABLED=false` (coordinates in images still work without it).

### Location details: coordinates and address

After a location is found, every image gets (`app/services/address.py`):

- `latitude`, `longitude`: the centre of the footprint.
- `address`: country and state/province from the built-in Natural Earth boundaries (works offline). When a geocoder is reachable, Nominatim reverse geocoding adds district, county/taluk, city/town/village, suburb, road, house number and postcode, whichever exist there.
- `placeName`: the full readable name, e.g. "Pattikad, Thrissur, Kerala, 680652, India".

The detail asked for follows the precision of the location: exact points (EXIF, coordinates, a user's click) go down to the building, approximate OCR areas stop at suburb/village, and large rasters stop at city, county or state. `address.detail` says which level was used.

Images located before this existed can be filled in with `docker compose exec worker python scripts/backfill_addresses.py`.

Known limitations:
- Footprints crossing the antimeridian (180°) are not split.
- EXIF GPS alone gives a point, not an area. The OCR extent is an estimate (see above).
- Raw scenes with RPC models are projected at the scene's mean height unless `METADATA_DEM_PATH` is set: hilly terrain seen off-nadir shifts the footprint (see [docs/LOCATION.md](docs/LOCATION.md)).
- OCR needs readable labels. Satellite imagery without text, or labels only in a script that isn't installed, falls through to review.
- Step 3, visual geolocation, finds only places in its reference pack, in imagery of roughly 2.5–20 m per pixel covering at least ~2.5 km; one reference date per place, so a different season can hide it (see [docs/VISUAL.md](docs/VISUAL.md)). It takes about 30 s per image found and up to about 2.5 minutes when nothing is found, on a CPU.

---

## API summary

Full reference for the World Map developer: **[docs/API.md](docs/API.md)**. Interactive docs are at `/docs`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/images` | List images. Filters: `country`, `status`, `method`, `source`, `dateFrom`, `dateTo`, `updatedSince`, `q`, `page`, `pageSize`. |
| GET | `/api/v1/images/{id}` | Full result (countries with coverage, GeoJSON footprint, method, confidence) |
| GET | `/api/v1/images/{id}/file` | Original file (stream, or `?redirect=true` for a presigned URL) |
| GET | `/api/v1/images/{id}/preview` | PNG preview (works for GeoTIFF/JP2 too) |
| POST | `/api/v1/images` | Manual upload (multipart, field `files`, multiple allowed) |
| POST | `/api/v1/images/{id}/confirm` | Set the location from a GeoJSON Point or Polygon. Method becomes `manual`, confidence 1.0. |
| POST | `/api/v1/images/{id}/reprocess` | Run the pipeline again |
| GET | `/api/v1/countries` | Countries that have images, with counts |
| GET | `/api/v1/countries/{iso}/images` | GeoJSON FeatureCollection for a country (alpha-2 or alpha-3 code) |
| GET | `/api/v1/watcher/status` | Watcher and folder status, counts, last error |
| POST | `/api/v1/watcher/rescan` | Trigger an immediate full rescan |
| GET | `/api/v1/health` | Health of the database, queue and storage |
| GET | `/api/v1/events` | Permanent event history, oldest first (`after`, `type`, `limit`); for catch-up |
| GET | `/api/v1/events/status` | Message broker, publisher and per-subscriber status (retained, pending, lag) |
| GET | `/api/v1/config/map` | Map tile layers for the UI |
| GET | `/api/v1/auth/config` | Login settings for the web app (public) |
| POST | `/api/v1/auth/login` | Sign in with a username and password; sets the session cookie (public) |
| GET | `/api/v1/auth/sso` | Automatic Windows sign-in through the reverse proxy |
| POST | `/api/v1/auth/logout` | Sign out |
| GET | `/api/v1/auth/me` | The signed-in user and their roles |
| POST | `/api/v1/auth/password` | Change your own password (local accounts) |
| GET, PUT | `/api/v1/users…` | Search Active Directory, list people with access, grant roles (admin) |

---

## Login (Active Directory)

Users sign in with their Active Directory username and password. **The API checks the password against AD itself, over LDAP(S)**: there is no separate login server. AD groups grant the roles: `SIC-Viewers` (view), `SIC-Operators` (also upload, reprocess, confirm locations, rescan), `SIC-Admins` (also manage users, event broker status).

- **Administrator:** the local account `administrator` (password from `SIC_ADMIN_PASSWORD`, default `123456`: change it after the first sign-in, by clicking your name). It grants access to AD users on the **Users** page by searching Active Directory. Grants are stored in the application's database.
- **Dev:** sign in at http://localhost:5173 as `alice`, `bob`, `carol` or `dave`, all with password `Passw0rd!` (the `openldap` container stands in for AD).
- **Production:** set the `LDAP_*` values for your AD (use `ldaps://`), plus HTTPS. Automatic Windows sign-in works through a reverse proxy with Windows Authentication, such as IIS.
- **Other applications** call the API with an API key (`X-API-Key`), listed in `config/api_clients.toml`.
- **`AUTH_ENABLED=false`** switches login off.

Full setup, the AD checklist and troubleshooting: **[docs/AUTH.md](docs/AUTH.md)**.

---

## Events to other applications

When a new image arrives (`image.detected`) and when it gets a location (`image.located`), the service publishes an event to a **message broker with history**: Redis Streams on the `eventbus` service, a separate, persistent and password-protected Redis on port `EVENTBUS_PORT` (6380).

- **Subscribers** are listed in `config/subscribers.toml`. Each gets its own stream `sic:events:<name>` with the event types it chose, a consumer group, and optionally a broker user that can read only that stream. File changes apply automatically.
- **No lost events:** each event is written to the `events` table in the same transaction as the change. The `publisher` service then copies it to the streams, in order, at least once.
- **History:** streams keep `EVENT_RETENTION_DAYS` (30) days and can be replayed. A new subscriber with `history = "all"` starts with that history. The `events` table keeps everything, behind `GET /api/v1/events`.

Guide for subscribing teams, with message format, rules and a Python example: **[docs/EVENTS.md](docs/EVENTS.md)**.

---

## Project layout

```
backend/
  app/
    main.py            FastAPI app (CORS, routers, /docs)
    config.py          settings from env vars
    db.py, dbtypes.py  engine per database (SQLite settings) and portable column types
    api/               routers: images, countries, watcher, health, auth, users, events (+ deps.py auth hook)
    auth/              login: Active Directory (LDAP), sessions, roles, API keys, local accounts
    events/            outbox, subscribers file, publisher to the event broker
    models/            SQLAlchemy models (images, countries, events, users, watcher_state)
    schemas/           Pydantic v2 schemas (camelCase JSON)
    ingest/            shared ingestion: validation, hashing, dedupe, store, queue
    watcher/           folder watcher: filters, stability, scanner, observer, mover, service
    services/          pipeline steps (metadata, ocr, visual), borders (in-memory index), country_lookup,
                       address, pipeline, preview
    worker.py          Celery app + task
  alembic/             migrations
  scripts/             make_samples.py (sample images)
  testset/             location test set: builder and evaluator (python -m testset.build / testset.evaluate)
  tests/               pytest suite
db/init/               load_countries.py (Natural Earth → countries, admin_regions); data/ for offline zips
config/                subscribers.toml (events), api_clients.toml (API keys)
dev/ldap/              test users for the dev directory (stands in for Active Directory)
frontend/              React + Vite + TypeScript UI (Dockerfile = dev, Dockerfile.prod = Nginx)
watch/                 dev stand-in for the shared folder
docs/                  API.md (for the World Map app), AUTH.md (login), EVENTS.md (subscribers),
                       LOCATION.md (what the metadata step reads, accuracy), TESTSET.md (location test set)
testdata/              the test set once built (not in git)
```

**Offline installs:** download `ne_10m_admin_0_countries.zip` from naturalearthdata.com, put it in `db/init/data/`, and the loader uses it instead of downloading.
