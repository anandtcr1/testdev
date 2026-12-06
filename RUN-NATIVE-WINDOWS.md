# Running the backend (uvicorn) and frontend (npm run dev) on Windows, offline

This runs the application's own processes directly on Windows, for development: the API with
uvicorn, the Celery worker, the folder watcher and the Vite dev server. Redis, object storage, the
event broker and the development LDAP server have no Windows versions, so they keep running in
Docker Desktop, from the images in `sic-images.tar.gz`. Everything needed is in this folder; no
internet connection is used.

| Runs natively on Windows | Runs in Docker Desktop |
|---|---|
| API: `uvicorn` on http://localhost:8080 | `redis` (task queue), port 6379 |
| Worker: `celery` (the processing pipeline) | `storage` (SeaweedFS, S3), port 8333 |
| Watcher: `python -m app.watcher` (the `watch` folder) | `eventbus` (events to other apps), port 6380 |
| Publisher: `python -m app.events` (optional) | `openldap` (stands in for Active Directory), port 389 |
| Frontend: `npm run dev` on http://localhost:5173 | one-off: database setup (`migrate`) |

What is in this folder for it:

| Path | What |
|---|---|
| `installers\python-3.12.10-amd64.exe` | Python 3.12 (the version the application uses) |
| `installers\node-v22.23.5-x64.msi` | Node.js 22 LTS |
| `installers\tesseract-ocr-w64-setup-5.4.0.20240606.exe`, `installers\tessdata\` | Tesseract OCR, plus English, Malayalam and Arabic language data |
| `installers\wsl.3.0.5.0.x64.msi`, `installers\DockerDesktopInstaller.exe` | WSL 2 and Docker Desktop, for the services that run in Docker |
| `pythonPackages\windows\` | every Python package for Windows (94 wheels) and `requirements-windows.txt`, plus `ruff` (lint) |
| `pythonPackages\linux-docker\` | the same for the Docker image (only for changing the image, see its README) |
| `frontend\node_modules\` | the frontend's packages, installed for Windows (with the `.cmd` launchers in `node_modules\.bin`) |
| `sic-images.tar.gz` | the Docker images |
| `native\env.ps1`, `native\native.env` | loads the settings for a native run into PowerShell |
| `docker-compose.native.yml` | publishes the Docker services' ports on localhost |
| `refdata\testsites\` | the visual step's reference pack |

All commands are for **PowerShell**, run from the project folder (here `C:\work\SatelliteImageClassifier`;
use your own path).

---

## 1. Install the prerequisites (once)

1. **Python 3.12**: run `installers\python-3.12.10-amd64.exe`. Tick **"Add python.exe to PATH"**.
2. **Node.js 22**: run `installers\node-v22.23.5-x64.msi` (defaults are fine).
3. **Tesseract OCR**: run `installers\tesseract-ocr-w64-setup-5.4.0.20240606.exe`, install to the
   default `C:\Program Files\Tesseract-OCR`. Then copy the three files from `installers\tessdata\`
   into `C:\Program Files\Tesseract-OCR\tessdata\` (replace if asked). `native\env.ps1` puts
   Tesseract on the PATH for you.
4. **WSL 2 and Docker Desktop**: if not installed yet, follow step 1 of `RUN-DOCKER-WINDOWS.md`
   (offline installers in `installers\`). Give Docker at least 4 GB of memory for this setup.
5. Allow PowerShell to run the project's scripts (once, for your user):
   ```powershell
   Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
   ```

Open a **new** PowerShell window afterwards and check:
```powershell
python --version      # Python 3.12.10
node --version        # v22.23.5
docker --version
```

## 2. Load the Docker images and edit `.env` (once)

```powershell
cd C:\work\SatelliteImageClassifier
docker load -i sic-images.tar.gz
```

Edit `.env` (Notepad or VS Code; it is a hidden-style name but Explorer shows it):

* Passwords: `SIC_ADMIN_PASSWORD` (the local `administrator` login), `SECRET_KEY`, `S3_SECRET_KEY`,
  `EVENTBUS_PASSWORD`.
* No internet: `GEOCODER_ENABLED=false` (or `GEOCODER_URL` = your internal Nominatim).
* Map tiles: `MAP_TILE_URL` = your internal tile server; `MAP_SATELLITE_URL=` (empty hides it).

Database, Redis, storage and paths for the native run are set in `native\native.env`; you do not
need to change them.

## 3. Create the Python environment (once)

```powershell
cd C:\work\SatelliteImageClassifier\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --no-index --find-links ..\pythonPackages\windows --upgrade pip
pip install --no-index --find-links ..\pythonPackages\windows -r ..\pythonPackages\windows\requirements-windows.txt
python -c "import fastapi, rasterio, torch, faiss, cv2, celery; print('packages OK')"
cd ..
```

`--no-index` makes pip use only the folder (no internet). This takes a few minutes (PyTorch is large).

The frontend needs no install step: `frontend\node_modules` is already installed for Windows.
(Do not run `npm install` offline; it would try to reach the npm registry.)

## 4. Start the Docker services and set up the database

```powershell
cd C:\work\SatelliteImageClassifier
. .\native\env.ps1
docker compose -f docker-compose.yml -f docker-compose.native.yml up -d redis eventbus storage openldap
docker compose ps
```

`. .\native\env.ps1` (a dot, a space, then the path) loads `.env` plus `native\native.env` into this
PowerShell window, activates `backend\.venv` and creates the `data` and `watch` folders. Run it in
**every** new PowerShell window you use for the application.

Then, **once**, create the database (tables, the `administrator` login, country and province
borders). This one step runs in Docker because it needs GDAL; it writes `data\sic.db`:

```powershell
docker run --rm --env-file .env -e DATABASE_URL=sqlite:////data/sic.db `
  -v "${PWD}\data:/data" -v "${PWD}\backend:/app" -v "${PWD}\db\init:/app/db_init" `
  satellite-image-classifier-backend:dev migrate
```

It ends with "Loaded 258 countries" and "Loaded 4589 states/provinces". (Run it again after
updating the code if the update adds database migrations; it skips what is already done.)

## 5. Run the application: one PowerShell window per process

In each window, first:
```powershell
cd C:\work\SatelliteImageClassifier
. .\native\env.ps1
```

| Window | Command | Notes |
|---|---|---|
| 1. API | `cd backend; uvicorn app.main:app --host 127.0.0.1 --port 8080 --reload --reload-dir app` | Restarts by itself when you change Python code under `backend\app` |
| 2. Worker | `cd backend; celery -A app.worker worker --pool=solo --loglevel=INFO` | `--pool=solo` is required on Windows. Restart it (Ctrl+C, run again) after code changes |
| 3. Watcher | `cd backend; python -m app.watcher` | Picks up images copied into the `watch` folder |
| 4. Frontend | `cd frontend; npm run dev` | Hot reload. Open **http://localhost:5173** |
| 5. Publisher (optional) | `cd backend; python -m app.events` | Only if other applications read events (docs\EVENTS.md) |

Worker with automatic restart on code changes (instead of the plain command in window 2):
```powershell
watchmedo auto-restart --directory=app --pattern=*.py --recursive -- celery -A app.worker worker --pool=solo --loglevel=INFO
```

## 6. Check that it works

* http://localhost:8080/api/v1/health shows
  `{"status":"ok","checks":{"database":"ok","queue":"ok","storage":"ok"}}`.
* http://localhost:5173: sign in as `administrator` with your `SIC_ADMIN_PASSWORD`, or a
  development LDAP user (`alice` = admin, `bob` = operator, `carol` = viewer; password `Passw0rd!`).
* Copy a test image into the watch folder and watch window 2:
  ```powershell
  Copy-Item testdata\satellite-ortho\s2-iceland-2023-07-clear\stripped.jpg watch\iceland-test.jpg
  ```
  The worker logs "Step metadata -> 0", "Step ocr -> 0", then "Visual step ...: checked match in
  ~45 s" and "visual (confidence 0.90) -> completed [IS]". It appears in the web UI as Iceland.

## Tests and lint

In a window with `. .\native\env.ps1` loaded and the Docker services running (step 4):

```powershell
cd backend
$env:TEST_REDIS_URL = "redis://localhost:6379/14"   # the tests use Redis database 14
python -m pytest -q
pip install --no-index --find-links ..\pythonPackages\windows ruff   # once
ruff check app tests visual_pack testset
```

The tests use their own temporary SQLite database, not `data\sic.db`. They were run on Linux
(236 pass); natively on Windows they have not been run yet. If some fail on Windows only, run them
in Docker instead: `docker compose run --rm --no-deps backend python -m pytest -q`.

## Daily use

* Start: Docker Desktop running, then step 4's `docker compose ... up -d ...` line (the services
  stay up across restarts of your programs), then the windows of step 5.
* Stop: Ctrl+C in each window; `docker compose stop redis eventbus storage openldap`.
* The database is `data\sic.db`; uploaded files are in Docker's `storage_data` volume.

## Do not run both ways at once

Do not start the Docker versions of the application (`docker compose up -d` with no service names
starts `backend`, `worker`, `watcher`, `publisher` and `frontend` too) while the native processes
run: they share the Redis queue, and a Docker worker would take jobs for images it cannot find in
its own database. To switch back to Docker, stop the native windows, then `docker compose up -d`.

## Troubleshooting

| Problem | Fix |
|---|---|
| `... cannot be loaded because running scripts is disabled` | Step 1.5: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| `port is already allocated` / `address already in use` on 6379 or 389 | Something on the PC uses it. Add `NATIVE_REDIS_PORT=16379` (or `NATIVE_LDAP_PORT=1389`) to `.env`, and change `REDIS_URL` (or `LDAP_URL`) in `native\native.env` to that port |
| Health shows `"queue":"error"` or `"storage":"error"` | The Docker services are not running: step 4's `docker compose ... up -d ...` line, then `docker compose ps` |
| OCR: `tesseract is not installed or it's not in your PATH` | Install Tesseract to the default folder (step 1.3), then open a new window and run `. .\native\env.ps1` again |
| `unable to open database file` | Run `. .\native\env.ps1` in that window (it sets `DATABASE_URL`), and step 4's database setup once |
| Visual step: "Visual step disabled: cannot load the reference pack" | `refdata\testsites` must be in the project folder (`VISUAL_PACK_PATH` in `native\native.env`) |
| `npm run dev`: `'vite' is not recognized` | `frontend\node_modules\.bin\vite.cmd` is missing: take `frontend\node_modules` again from the `toDev` copy |
| `npm run dev`: errors about `@esbuild` or `rollup` binaries | `frontend\node_modules` is not the Windows one. Take it again from the `toDev` copy (it contains `node_modules\@esbuild\win32-x64`) |
| Very slow first image | The worker loads the visual model and pack on its first image (a few seconds) |

## How this was checked

On 6 December 2026, before leaving the internet-connected machine (a Linux PC; Windows itself
was not available there):

* The Windows Python packages were resolved for Windows / Python 3.12 and then resolved again with
  the network off from `pythonPackages\windows` alone: identical, nothing missing.
* `frontend\node_modules` was installed for Windows (`npm ci --os=win32 --cpu=x64`), its launchers
  in `.bin` were generated as Windows `.cmd`/`.ps1` files (npm's `cmd-shim`), and every native
  binary in it was checked to be a Windows build (`esbuild.exe`, rollup's `.node` modules).
* `native\env.ps1` was run in PowerShell 7 and loaded the expected settings.
* The procedure of steps 4–6 was run end to end on the Linux PC with the same settings: the Docker
  services with `docker-compose.native.yml`, the database setup into `data\sic.db` with no network,
  the API, the worker with `--pool=solo` and the watcher as plain processes. Health was OK on all
  three checks, and a stripped Sentinel-2 image of Iceland dropped into `watch` was located by the
  visual step (confidence 0.90, completed) in 46 s.

Not checked on Windows itself: the installers, and the Windows builds of the packages actually
running. If something in steps 1–3 fails there, the error message is what to look at first.
