# Start here: SatelliteImageClassifier on an offline Windows PC

This folder holds everything needed to run and develop the application on a Windows PC with no
internet: the source code, the installers, the Python and Node packages, the Docker images, the
reference data and test images.

## Which guide to follow

| You want to | Read |
|---|---|
| Understand what the application does, how it works and which models it uses | `APPLICATION-OVERVIEW.md` |
| Run everything in Docker Desktop (simplest; code edits still reload) | `RUN-DOCKER-WINDOWS.md` |
| Run the API with `uvicorn` and the frontend with `npm run dev` directly on Windows | `RUN-NATIVE-WINDOWS.md` |
| Details of a part (API, events, visual step, deployment) | `README.md`, `docs\` |

Both run guides need Docker Desktop (Redis, storage and LDAP have no Windows versions), so start
with step 1 of `RUN-DOCKER-WINDOWS.md` in either case.

## What is in this folder

| Path | What | Size |
|---|---|---|
| `backend\`, `frontend\`, `db\`, `config\`, `dev\`, `native\`, `docs\` | source code and settings | |
| `.env` | the settings used (edit passwords and map/geocoder URLs, see the guides) | |
| `docker-compose*.yml` | how the containers run | |
| `sic-images.tar.gz` | the five Docker images (`docker load -i sic-images.tar.gz`) | 1.1 GB |
| `installers\` | Python 3.12, Node.js 22, Tesseract OCR (+ language data), WSL 2, Docker Desktop | 1.1 GB |
| `pythonPackages\windows\` | every Python package as Windows wheels, for `pip install --no-index` | |
| `pythonPackages\linux-docker\` | the same for the Docker image (only to rebuild it offline) | 820 MB together |
| `frontend\node_modules\` | the frontend's packages, already installed for Windows | 88 MB |
| `refdata\testsites\` | the visual step's reference pack (images, keypoints, DINOv2 model) | 3.5 GB |
| `testdata\` | test images with known locations | 564 MB |

## Copying it

* Copy the **whole** folder, including the files starting with a dot (`.env`, `.gitattributes`,
  `.gitignore`, `.dockerignore`), e.g. to `C:\work\SatelliteImageClassifier`. A short path like that
  is best: the deepest file is 128 characters below the project folder, well within Windows'
  260-character limit from such a path.
* Any drive format works: the largest file is 2.1 GB (`refdata\testsites\vectors.f16.npy`), under
  FAT32's 4 GB limit. NTFS or exFAT copies the many small files faster.
* Do not let Git or an editor convert line endings of `.sh` files to CRLF (`.gitattributes` keeps
  them LF in Git).

## Not included (needs something on your network)

* **Map background**: the map tiles come from the internet by default. Offline, set `MAP_TILE_URL`
  in `.env` to an internal tile server; without one the map is blank but footprints still show.
* **Place names from coordinates** (geocoder): set `GEOCODER_ENABLED=false`, or `GEOCODER_URL` to an
  internal Nominatim. Countries and provinces still come from the built-in borders.
* **Active Directory**: the bundled `openldap` container stands in for it during development;
  point `LDAP_URL` and the related settings in `.env` at the real AD when it is available.
* **An editor and Git**: not in `installers\`. Use what your environment provides (VS Code is
  recommended; keep LF line endings for `.sh` files).
