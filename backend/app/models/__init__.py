"""ORM models. Importing this package registers every table on Base.metadata."""

from app.models.country import AdminRegion, Country
from app.models.event import Event
from app.models.enums import TERMINAL_STATUSES, ImageSource, ImageStatus, LocationMethod
from app.models.image import Image, ImageCountry
from app.models.user import LocalUser, UserAccess
from app.models.watcher_state import WATCHER_STATE_ID, WatcherState

__all__ = [
    "TERMINAL_STATUSES",
    "WATCHER_STATE_ID",
    "AdminRegion",
    "Country",
    "Event",
    "Image",
    "ImageCountry",
    "ImageSource",
    "ImageStatus",
    "LocalUser",
    "LocationMethod",
    "UserAccess",
    "WatcherState",
]
