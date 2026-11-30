"""One parser per rental site: alert email HTML -> `RawListing` list."""

from collections.abc import Callable
from datetime import datetime

from appart_lyon.models import RawListing

Parser = Callable[[str, datetime], list[RawListing]]
