# Running the whole application in Docker Desktop on Windows, offline

The simplest way to run SatelliteImageClassifier on a Windows PC without internet: every part
(API, worker, watcher, web UI, Redis, storage, LDAP) runs in Docker Desktop from the images in
`sic-images.tar.gz`. Nothing is installed on Windows except WSL and Docker Desktop. To run the
Python and Node processes directly on Windows instead (uvicorn, `npm run dev`), see
`RUN-NATIVE-WINDOWS.md`.

All commands are for **PowerShell**, run from the project folder (here
`C:\work\SatelliteImageClassifier`; use your own path).

## 1. Install WSL 2 and Docker Desktop (once, as administrator)

Skip this if `docker --version` and `wsl --version` already work.

1. Turn on the Windows features WSL needs (PowerShell **as administrator**), then restart Windows:
   ```powershell
   dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart
   dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart
   ```
   Virtualisation must be enabled in the PC's BIOS/UEFI (it usually is).
2. Install WSL: run `installers\wsl.3.0.5.0.x64.msi`. Then, in PowerShell: `wsl --version`.
3. Install Docker Desktop: run `installers\DockerDesktopInstaller.exe`, keep **"Use WSL 2 instead of
   Hyper-V"** ticked. Restart if asked, start Docker Desktop, skip the sign-in (not needed).
   Docker Desktop is free for personal use, education and small businesses (under 250 employees
   and under USD 10 million revenue); larger organisations need a paid Docker subscription.
4. Memory: Docker gets half the PC's RAM by default; the application wants at least 8 GB (the
   visual step loads a 1.2 GB model per worker process). If the PC has 16 GB or less, create
   `C:\Users\<you>\.wslconfig` containing
   ```
   [wsl2]
   memory=8GB
   ```
   then run `wsl --shutdown` and start Docker Desktop again.

## 2. Copy the folder and load the images (once)

Copy the whole folder (including the hidden-looking `.env`) to e.g. `C:\work\SatelliteImageClassifier`.

```powershell
cd C:\work\SatelliteImageClassifier
docker load -i sic-images.tar.gz
docker images          # satellite-image-classifier-backend:dev, -frontend:dev, redis, seaweedfs, openldap
```

## 3. Edit `.env` (once)

Open `.env` in Notepad or VS Code and change:

| Setting | To |
|---|---|
| `SIC_ADMIN_PASSWORD`, `SECRET_KEY`, `S3_SECRET_KEY`, `EVENTBUS_PASSWORD` | your own values (the defaults are public) |
| `GEOCODER_ENABLED` | `false` (no internet), or `GEOCODER_URL` = an internal Nominatim |
| `MAP_TILE_URL` | your internal map tile server; `MAP_SATELLITE_URL=` (empty) hides that layer |
| `DEV_FORCE_POLLING` | `true` when the folder is on a Windows drive (`C:\...`), so code changes reload |

Keep `VISUAL_PACK_PATH=/refdata/testsites` (the `refdata` folder is mounted at `/refdata`).

## 4. Start

```powershell
docker compose up -d --no-build
docker compose ps
```

`--no-build` matters: without internet, building would fail; the loaded images are used instead.
The first start creates the database and loads the country borders from `db\init\data` (about a
minute). Then open **http://localhost:5173** and sign in as `administrator` with your
`SIC_ADMIN_PASSWORD` (development LDAP users: `alice` admin, `bob` operator, `carol` viewer,
password `Passw0rd!`).

Check:
```powershell
docker compose run --rm --no-deps backend python -m visual_pack check /refdata/testsites   # prints OK
Copy-Item testdata\satellite-ortho\s2-kerala-2023-03-clear\stripped.jpg watch\kerala-test.jpg
docker compose logs -f worker      # "... visual (confidence 0.90) -> completed [IN]" after about a minute
```

## Daily use

| Task | Command |
|---|---|
| Start / stop | `docker compose up -d --no-build` / `docker compose stop` |
| Logs | `docker compose logs -f worker` (or `backend`, `watcher`, `frontend`) |
| Backend tests | `docker compose run --rm --no-deps backend python -m pytest -q` |
| Restart after changing `.env` | `docker compose up -d --no-build` (recreates what changed) |
| Reset all data | `docker compose down -v` (deletes the database and stored images) |

Code changes: `backend\` and `frontend\` are mounted into the containers, so edits on Windows
take effect immediately (API and frontend reload; worker and watcher restart themselves). Use an
editor that keeps **LF** line endings for `.sh` files (VS Code shows LF/CRLF in the status bar).

Lint with ruff on Windows (from the native Python environment of `RUN-NATIVE-WINDOWS.md` step 3,
or any Python 3.12): `pip install --no-index --find-links pythonPackages\windows ruff`, then
`ruff check backend`.

## Troubleshooting

| Problem | Fix |
|---|---|
| `docker compose up` tries to pull or build | Add `--no-build`; check `docker images` lists the five images (step 2) |
| `migrate` fails: cannot download Natural Earth | `db\init\data\` must contain `ne_10m_admin_0_countries.zip` and `ne_10m_admin_1_states_provinces.zip` |
| backend exits with `bash\r: No such file or directory` | `backend\entrypoint.sh` got Windows line endings: in VS Code, click "CRLF" in the status bar, choose LF, save |
| Code changes are not picked up | `DEV_FORCE_POLLING=true` in `.env`, then `docker compose up -d --no-build` |
| Port 5173, 8080, 8333 or 6380 already in use | Set `FRONTEND_PORT`, `API_PORT`, `STORAGE_PORT` or `EVENTBUS_PORT` in `.env` |
| Map has no background | Expected offline: set `MAP_TILE_URL` to an internal tile server (footprints still show) |
| Slow, or the worker is killed | Give WSL more memory (step 1.4) |
