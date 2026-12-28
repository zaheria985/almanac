"""Application settings (environment variables ALMANAC_<NAME>, 12-factor).

Any text setting can also come from a file: ALMANAC_<NAME>_FILE (swarm secrets under
/run/secrets). The file wins over ALMANAC_<NAME>. Settings with fixed valid values are checked at
start with a plain message.
"""

import os
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .fields import FIELDS


class Settings(BaseSettings):
    # env_ignore_empty: a blank line such as ALMANAC_BLANKETS= in .env means "use the default"
    model_config = SettingsConfigDict(
        env_prefix="ALMANAC_", env_file=".env", extra="ignore", env_ignore_empty=True
    )

    data_dir: Path = Path("data")
    dev_mode: bool = False  # local development only; never set in a deployed stack
    # Local days and midnights are counted in this zone (an IANA name such as America/Denver).
    # Set it: the default UTC is only a safe fallback. The pages take the zone from the server.
    tz: str = "UTC"
    # Origins allowed to call the read API from a browser (for example Home Assistant), comma
    # separated. Empty: only the app's own pages.
    cors_origins: Annotated[list[str], NoDecode] = []
    # Pages allowed to frame the weather page (Content-Security-Policy frame-ancestors, after
    # 'self'), comma separated, for example a Home Assistant dashboard. Empty: only 'self'.
    frame_ancestors: Annotated[list[str], NoDecode] = []
    # The gateway's local web interface, e.g. http://<gateway LAN address>. Empty: no polling.
    gateway_url: str = ""
    poll_interval: int = 60  # seconds between polls (the design notes: "about once a minute")
    gateway_timeout: float = 10.0  # seconds per request
    # "auto" polls when gateway_url is set; "on"/"off" force it.
    collector: Literal["auto", "on", "off"] = "auto"
    # The day the station went into service (YYYY-MM-DD). Empty: the first day with outdoor
    # readings. Days before it are never shown as station days; the history import starts here.
    station_start: date | None = None
    # Calibration offsets, plain numbers added to a measured value, as JSON:
    # ALMANAC_CALIBRATION='{"out_temp": -0.5}' (the design notes, Data, quality check 4).
    calibration: dict[str, float] = {}
    # Overrides of the quality-check limits (almanac/qc.py), as JSON, for example
    # ALMANAC_QC_LIMITS='{"out_temp": {"spike_per_min": 6}}'.
    qc_limits: dict[str, dict[str, float]] = {}
    # Healthz says "stale" when the last good poll is older than this (seconds).
    stale_after: int = 300
    # Weather Service forecast and alerts (api.weather.gov) for ALMANAC_LATITUDE/LONGITUDE, and
    # air quality (Open-Meteo). "auto": on when the position is set. Only the position as set
    # (2 decimals) and the User-Agent below are sent.
    forecast: Literal["auto", "on", "off"] = "auto"
    forecast_interval: int = 3600  # seconds between forecast (and air quality) fetches
    alert_interval: int = 300  # seconds between Weather Service alert checks
    # Forecast age: past "old" the cards grey and say how old; past "unavailable" they stop
    # showing numbers and say "forecast unavailable since ...". Alerts: past alert_stale_after
    # the area box says alerts are unavailable instead of "no active alerts".
    forecast_old_after: int = 7200
    forecast_unavailable_after: int = 43200
    alert_stale_after: int = 1200
    # Contact added to the User-Agent sent to the Weather Service and NOAA (they ask for one so
    # they can reach you about a problem), e.g. "you@example.com" or a project URL. Empty: a
    # generic User-Agent with no contact.
    contact: str = ""
    # Pollen from the Kleenex pollen forecast (unofficial; US only): the town or ZIP code the
    # page is asked for. Empty: off.
    # Fetched every pollen_interval seconds; past "old" the card greys and says how old, past
    # "unavailable" it shows no levels and says "pollen unavailable since ...".
    pollen_place: str = ""
    pollen_interval: int = 14400
    pollen_old_after: int = 32400
    pollen_unavailable_after: int = 129600
    # The night window for the Tonight card (7 pm to 8 am by default), local hours.
    night_start_hour: int = 19
    night_end_hour: int = 8
    # Horse blanket guidance (optional): per group of horses, garments by "below this many °F"
    # (the lower of the predicted yard low and the coldest feels-like in the night window), as
    # JSON, e.g. [{"horses": "Pony", "below": [[20, "300 g"], [35, "sheet"]]}].
    # Empty (the default): no blanket lines on the Tonight card.
    blankets: list[dict[str, Any]] = []
    blanket_none: str = "no blankets"
    # What counts as a calm, clear night (forecast night-average wind and sky cover), and how
    # many scored nights before a yard correction is learned; until then the area forecast low
    # is used with nothing taken off (the design notes, Yard correction 4).
    calm_wind_mph: float = 5.0
    clear_sky_pct: float = 30.0
    yard_learn_after_nights: int = 30
    # Yard wind ratio (station hourly mean wind / forecast wind, night-window hours): median of
    # the paired hours, clamped, recomputed daily; "known" once this many nights each have at
    # least yard_wind_min_hours paired hours (the decision notes, Yard wind).
    yard_wind_known_after_nights: int = 14
    yard_wind_min_hours: int = 4
    yard_wind_ratio_min: float = 0.2
    yard_wind_ratio_max: float = 1.0
    yard_wind_lookback_nights: int = 60
    # Frost risk and yard warnings (the design notes, Warnings); every threshold is a setting.
    frost_f: float = 36.0
    freeze_f: float = 32.0
    hard_freeze_f: float = 28.0
    high_wind_gust_mph: float = 30.0
    heavy_rain_in_h: float = 0.30
    heat_notice_wbgt: float = 80.0
    heat_warning_wbgt: float = 88.0
    fire_humidity: float = 25.0
    fire_wind_mph: float = 15.0
    fire_dry_days: int = 3
    station_silent_after: int = 900
    # The weather page: the place name it shows, and the position used for sunrise, sunset,
    # the clear-sky sun, the forecast and the radar map (2 decimals are plenty). Unset, those
    # parts of the page show a dash.
    place_name: str = ""
    latitude: float | None = None
    longitude: float | None = None
    # Live-stream links shown under the radar (optional), as JSON:
    # [{"name": "My local storm channel", "url": "https://...", "always": true}]. "always" marks a
    # stream that is live around the clock. Empty: the links box is not shown.
    streams: list[dict[str, Any]] = []
    # Label for the gateway's channel 1 temperature sensor (WN31/WH31 style extra sensor), shown
    # on the past pages' station list. Empty: the channel is still stored but not shown.
    extra_temp1_label: str = ""
    # Area history (docs/formulas.md): NOAA daily summaries (GHCN-Daily ids such as
    # USC00123456) for a primary climate station and an optional cross-check station, kept in
    # their own table and never mixed into the station record. Names come from the
    # *_name settings (or the id). The first load is a command (python -m almanac.cli
    # area-history load); after that the app refreshes the last area_refresh_days days once a
    # day at area_refresh_hour (local), but only once a first load exists. "off" stops the daily
    # refresh. Empty primary: no area history (the pages say so).
    area_primary: str = ""
    area_primary_name: str = ""
    area_crosscheck: str = ""
    area_crosscheck_name: str = ""
    area_start: date = date(1991, 1, 1)  # the normals period 1991-2020 needs 1991 onwards
    area_refresh: str = "on"
    area_refresh_hour: int = 5
    area_refresh_days: int = 120
    area_request_pause: float = 2.0  # seconds between requests to NOAA

    # Lightning map (the decision notes, Lightning map): network strikes from Home Assistant's
    # Blitzortung integration, read over the LAN from HA's REST API (GET /api/states) with a
    # long-lived token (give it as a swarm secret: ALMANAC_HA_TOKEN_FILE). "auto": on when the
    # URL, the token and the position are all set. Nothing else is sent anywhere.
    # "push": no poller and no token; Home Assistant POSTs its current strikes to
    # /api/v1/strikes/ingest instead (the decision notes, Lightning map: push).
    ha_url: str = ""
    ha_token: SecretStr = SecretStr("")
    strikes: Literal["auto", "on", "off", "push"] = "auto"
    strike_poll_interval: int = 30
    # Shared token for POST /api/v1/strikes/ingest (push mode). Set: a push must carry it in
    # the X-Almanac-Token header (or "Authorization: Bearer <token>"), else 401. Empty: no check.
    ingest_token: SecretStr = SecretStr("")
    # Town labels on the lightning map, as JSON: [{"name": "Springfield", "lat": 39.8,
    # "lon": -89.65}]. Empty: the map shows its rings and the strikes without town labels.
    towns: list[dict[str, Any]] = []

    @field_validator("latitude", "longitude", mode="before")
    @classmethod
    def _blank_is_none(cls, v: object) -> object:
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    @field_validator("station_start", mode="before")
    @classmethod
    def _blank_date_is_none(cls, v: object) -> object:
        if isinstance(v, str) and v.strip() == "":
            return None
        return v

    @field_validator("dev_mode", mode="before")
    @classmethod
    def _blank_bool_is_false(cls, v: object) -> object:
        if isinstance(v, str) and v.strip() == "":
            return False
        return v

    @field_validator("collector", "forecast", "strikes", mode="before")
    @classmethod
    def _lower(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip().lower() or "auto"
        return v

    @field_validator("cors_origins", "frame_ancestors", mode="before")
    @classmethod
    def _split_origins(cls, v: object) -> object:
        if isinstance(v, str):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    @field_validator("tz")
    @classmethod
    def _known_zone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"ALMANAC_TZ={v!r} is not a known time zone") from exc
        return v

    @field_validator("poll_interval")
    @classmethod
    def _poll_range(cls, v: int) -> int:
        if not 10 <= v <= 600:
            raise ValueError("ALMANAC_POLL_INTERVAL must be between 10 and 600 seconds")
        return v

    @field_validator("forecast_interval")
    @classmethod
    def _forecast_range(cls, v: int) -> int:
        if v < 600:
            raise ValueError("ALMANAC_FORECAST_INTERVAL must be at least 600 seconds")
        return v

    @field_validator("alert_interval")
    @classmethod
    def _alert_range(cls, v: int) -> int:
        if v < 120:
            raise ValueError("ALMANAC_ALERT_INTERVAL must be at least 120 seconds")
        return v

    @field_validator("night_start_hour", "night_end_hour")
    @classmethod
    def _hour(cls, v: int) -> int:
        if not 0 <= v <= 23:
            raise ValueError("ALMANAC_NIGHT_START_HOUR / _END_HOUR must be 0 to 23")
        return v

    @field_validator("blankets")
    @classmethod
    def _blankets(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for group in v:
            if not isinstance(group.get("horses"), str) or not isinstance(group.get("below"), list):
                raise ValueError('ALMANAC_BLANKETS: each entry needs "horses" and "below"')
            for pair in group["below"]:
                if not (isinstance(pair, list) and len(pair) == 2 and isinstance(pair[1], str)):
                    raise ValueError('ALMANAC_BLANKETS: "below" holds [degrees F, garment] pairs')
                float(pair[0])
        return v

    @field_validator("streams")
    @classmethod
    def _streams(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for s in v:
            name = s.get("name", s.get("label"))
            url = s.get("url")
            if not isinstance(name, str) or not isinstance(url, str):
                raise ValueError('ALMANAC_STREAMS: each entry needs "name" and "url"')
            if not url.startswith(("https://", "http://")):
                raise ValueError("ALMANAC_STREAMS: each url must start with https:// or http://")
            out.append({"name": name, "url": url, "always": bool(s.get("always", False))})
        return out

    @field_validator("towns")
    @classmethod
    def _towns(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for t in v:
            try:
                lat, lon = float(t["lat"]), float(t["lon"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError('ALMANAC_TOWNS: each entry needs "name", "lat" and "lon"') from exc
            if not isinstance(t.get("name"), str) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError('ALMANAC_TOWNS: each entry needs "name", "lat" and "lon"')
            out.append({"name": t["name"], "lat": lat, "lon": lon})
        return out

    @model_validator(mode="after")
    def _known_fields(self) -> "Settings":
        unknown = sorted((set(self.calibration) | set(self.qc_limits)) - set(FIELDS))
        if unknown:
            raise ValueError(
                f"ALMANAC_CALIBRATION / ALMANAC_QC_LIMITS name unknown values: {unknown}"
            )
        return self

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def start_day(self) -> date:
        """The station start as a date. archive.with_station_start fills an unset
        ALMANAC_STATION_START with the first day of outdoor readings; with no readings at all
        yet, today (local) is the start."""
        if self.station_start is not None:
            return self.station_start
        return datetime.now(self.zone).date()

    @property
    def forecast_enabled(self) -> bool:
        if self.forecast == "auto":
            return self.latitude is not None and self.longitude is not None
        return self.forecast == "on" and self.latitude is not None and self.longitude is not None

    @property
    def collector_enabled(self) -> bool:
        if self.collector == "auto":
            return bool(self.gateway_url)
        return self.collector == "on"

    @property
    def sqlalchemy_url(self) -> str:
        return f"sqlite:///{self.data_dir / 'almanac.db'}"


_PATH_FIELDS = {"data_dir"}


def _secrets_from_files() -> dict[str, str]:
    """ALMANAC_<NAME>_FILE for any text setting: the value is that file's content."""
    values: dict[str, str] = {}
    for name in Settings.model_fields:
        if name in _PATH_FIELDS:
            continue
        path = os.environ.get(f"ALMANAC_{name.upper()}_FILE", "").strip()
        if path:
            values[name] = Path(path).read_text().strip()
    return values


@lru_cache
def get_settings() -> Settings:
    return Settings(**_secrets_from_files())  # type: ignore[arg-type]
