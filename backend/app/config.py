"""Application settings, read from environment variables (see .env.example)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    """All runtime configuration. Field names map to UPPER_CASE env vars."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # --- general ---
    app_name: str = "SatelliteImageClassifier"
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:5173"

    # ---- Login: Active Directory (LDAP) accounts checked by this service; see docs/AUTH.md
    auth_enabled: bool = False
    # Signs session cookies and preview/download links. URL_SIGNING_KEY is the older name.
    secret_key: str = Field(
        "change-me-to-a-long-random-string", validation_alias=AliasChoices("SECRET_KEY", "URL_SIGNING_KEY")
    )
    session_idle_minutes: int = Field(480, ge=5)  # signed out after this long without using the app
    session_max_hours: int = Field(12, ge=1)  # and always after this long: sign in again
    session_cookie_secure: Literal["auto", "always", "never"] = "auto"  # auto: Secure when the request is HTTPS
    login_max_failures: int = Field(5, ge=1)  # per username, then locked for login_lock_minutes
    login_lock_minutes: int = Field(15, ge=1)
    # Local administrator (not in AD), created on first start; change the password in the app afterwards
    sic_admin_username: str = "administrator"
    sic_admin_password: str = ""  # empty: no local administrator is created
    # Directory. Several LDAP_URL values (comma-separated) are tried in order: domain controllers.
    ldap_url: str = ""
    ldap_vendor: Literal["ad", "other"] = "ad"
    ldap_bind_dn: str = ""  # read-only service account used to find users and groups
    ldap_bind_password: str = ""
    ldap_users_dn: str = ""
    ldap_username_attribute: str = "sAMAccountName"
    ldap_user_object_class: str = "person"
    ldap_user_filter: str = ""  # extra filter, e.g. skip disabled AD accounts (see .env.example)
    ldap_groups_dn: str = ""
    ldap_group_object_class: str = "group"
    ldap_ca_file: str = ""  # PEM of the internal CA for ldaps:// (empty: the system trust store)
    ldap_timeout_seconds: float = 10.0
    sic_group_viewers: str = "SIC-Viewers"
    sic_group_operators: str = "SIC-Operators"
    sic_group_admins: str = "SIC-Admins"
    # Automatic Windows login: a reverse proxy with Windows Authentication (IIS, or Apache/Nginx with
    # Kerberos) puts the signed-in user in SSO_HEADER on /api/v1/auth/sso. Trusted only from these
    # proxy addresses (comma-separated IPs or networks). Empty: automatic login is off.
    sso_header: str = "X-Remote-User"
    sso_trusted_proxies: str = ""
    # Other applications calling the API with an API key (X-API-Key header)
    api_clients_file: str = "/config/api_clients.toml"

    @property
    def role_groups(self) -> dict[str, str]:
        """AD group name -> role."""
        return {
            self.sic_group_viewers: "viewer",
            self.sic_group_operators: "operator",
            self.sic_group_admins: "admin",
        }

    # ---- Events to other applications (message broker: Redis Streams on the "eventbus" service)
    events_enabled: bool = True
    eventbus_url: str = "redis://eventbus:6379/0"  # admin connection used by the publisher and the API
    event_stream_prefix: str = "sic:events:"  # one stream per subscriber: <prefix><name>
    event_retention_days: int = Field(30, ge=1)  # history kept in the broker (the database keeps all)
    subscribers_file: str = "/config/subscribers.toml"
    event_poll_seconds: float = Field(0.5, gt=0)

    # ---- Map tiles shown in the web UI (fetched by the user's browser, so use URLs it can reach).
    # Air-gapped: point MAP_TILE_URL at your internal OpenStreetMap tile server and leave
    # MAP_SATELLITE_URL empty (the layer is then hidden) or point it at internal imagery tiles.
    map_tile_url: str = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    map_tile_attribution: str = "&copy; OpenStreetMap contributors"
    map_max_zoom: int = Field(19, ge=1, le=24)
    map_satellite_url: str = (
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
    )
    map_satellite_attribution: str = "Imagery &copy; Esri"

    # --- database / queue ---
    database_url: str = "sqlite:////var/lib/sic/sic.db"  # SQL Server / PostgreSQL: see app/db.py
    redis_url: str = "redis://redis:6379/0"

    # --- object storage (any S3-compatible service) ---
    s3_endpoint_url: str | None = "http://storage:8333"
    s3_public_endpoint_url: str | None = None  # endpoint reachable by browsers, for presigned URLs
    s3_access_key: str = "sic-access-key"
    s3_secret_key: str = "sic-secret-key-change-me"
    s3_region: str = "us-east-1"
    s3_bucket: str = "satellite-images"
    s3_init_on_startup: bool = True

    # --- uploads ---
    max_upload_mb: int = 2048

    # --- pipeline ---
    review_confidence_threshold: float = Field(0.6, ge=0.0, le=1.0)

    # --- step 1: metadata ---
    # Optional elevation model (any GDAL raster, heights above the WGS84 ellipsoid) for projecting
    # raw satellite scenes with RPC sensor models onto the terrain. Empty = the model's mean height.
    metadata_dem_path: str = ""
    # Drone photos: parts of an oblique view further than this from the camera (or above the
    # horizon) are cut off here.
    drone_max_range_m: float = Field(2000.0, gt=0)

    # --- step 2: OCR + geocoding ---
    ocr_enabled: bool = True
    ocr_languages: str = "eng"  # Tesseract languages, e.g. "eng+mal" (installed: eng, mal, ara)
    ocr_rotations: str = "0,90,-90"  # extra passes catch labels written along roads
    ocr_min_word_confidence: float = 60.0
    # Web-map zoom assumed for map screenshots located by place names; sets the estimated ground
    # extent drawn as the footprint (17 ~ 1.2 m/pixel at the equator). 0 = store only a point.
    ocr_screenshot_zoom: float = Field(17.0, ge=0.0, le=22.0)
    geocoder_enabled: bool = True
    geocoder_url: str = "https://nominatim.openstreetmap.org"
    geocoder_user_agent: str = "satellite-image-classifier/1.0"
    geocoder_email: str | None = None
    geocoder_country_codes: str = ""  # optional ISO alpha-2 list to restrict results, e.g. "in,ae"
    geocoder_min_interval_seconds: float = 1.0  # public Nominatim: max 1 request/second
    geocoder_timeout_seconds: float = 10.0
    geocoder_max_queries: int = 12
    geocoder_cache_days: int = 30
    # Reverse geocoding (coordinates -> district, city, village, road, postcode) for every located
    # image, through the same GEOCODER_URL service. Needs GEOCODER_ENABLED=true as well.
    geocoder_reverse_enabled: bool = True
    geocoder_language: str = "en"  # preferred language of place names (Accept-Language)

    # --- step 3: visual geolocation against a reference pack (docs/VISUAL.md) ---
    visual_enabled: bool = True
    visual_pack_path: str = ""  # folder of a pack built with python -m visual_pack build; empty = step off
    # Ground resolutions (metres per pixel) assumed for an image of unknown scale, tried in order
    visual_gsd_m: str = "10,20,5"
    visual_max_side: int = Field(4096, ge=512)  # larger images are read at reduced resolution
    visual_max_fragments: int = Field(64, ge=1)  # per assumed resolution; ~0.4 s each on a CPU
    visual_verify_cells: int = Field(12, ge=1)  # shortlisted reference cells checked geometrically
    visual_min_inliers: int = Field(20, ge=8)  # agreeing feature matches for a checked match
    visual_threads: int = Field(0, ge=0)  # CPU threads for the model; 0 = CPUs / WORKER_CONCURRENCY

    # --- folder watcher ---
    watch_folder: Path = Path("/data/watch")
    watch_extensions: str = ".tif,.tiff,.jp2,.ntf,.nitf,.jpg,.jpeg,.png"
    watch_mode: Literal["events", "polling"] = "polling"
    polling_interval_seconds: float = 5.0
    rescan_interval_seconds: int = 300
    file_stable_seconds: int = 10
    post_process_action: Literal["leave", "move"] = "leave"
    processed_folder: Path = Path("/data/watch/_processed")
    failed_folder: Path = Path("/data/watch/_failed")
    watcher_retry_max_seconds: int = 60

    @property
    def cors_origin_list(self) -> list[str]:
        return _split_csv(self.cors_origins)

    @property
    def visual_gsd_list(self) -> list[float]:
        return [float(v) for v in _split_csv(self.visual_gsd_m) if float(v) > 0]

    @property
    def watch_extension_set(self) -> frozenset[str]:
        exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in _split_csv(self.watch_extensions)}
        return frozenset(exts)


@lru_cache
def get_settings() -> Settings:
    return Settings()
