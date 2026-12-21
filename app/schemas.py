from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator


class SourceRequest(BaseModel):
    tmdb_id: str = Field(..., min_length=1, max_length=20, alias="tmdbId")
    media_type: Literal["movie", "tv"] = Field(..., alias="mediaType")
    season: int | None = None
    episode: int | None = None
    title: str | None = None
    original_title: str | None = Field(default=None, alias="originalTitle")
    year: str | None = None
    date: str | None = None
    last_air_date: str | None = Field(default=None, alias="lastAirDate")

    @field_validator("tmdb_id")
    @classmethod
    def numeric_tmdb_id(cls, value: str) -> str:
        if not value.isdigit():
            raise ValueError("tmdbId must contain digits only")
        return value

    @field_validator("episode")
    @classmethod
    def positive_episode(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError("episode must be >= 1")
        return value

    @field_validator("season")
    @classmethod
    def positive_season(cls, value: int | None) -> int | None:
        if value is not None and value < 1:
            raise ValueError("season must be >= 1")
        return value

    def validate_media_coordinates(self) -> None:
        if self.media_type == "tv" and (self.season is None or self.episode is None):
            raise ValueError("TV requests require season and episode")
        if self.media_type == "movie" and (self.season is not None or self.episode is not None):
            raise ValueError("Movie requests must not include season or episode")


class IngestRequest(BaseModel):
    request: SourceRequest
    events: list[dict[str, Any]] = Field(default_factory=list)


class SubtitleTrack(BaseModel):
    language: str | None = None
    language_name: str | None = None
    url: str | None = None
    label: str | None = None
    default: bool = False


class Variant(BaseModel):
    url: str | None = None
    proxy_url: str | None = None
    resolver_proxy_url: str | None = None
    requires_proxy: bool = False
    request_headers: dict[str, Any] = Field(default_factory=dict)
    url_details: dict[str, Any] = Field(default_factory=dict)
    quality: str | None = None
    type: str | None = None
    codec: str | None = None
    language: str | None = None
    language_name: str | None = None
    audio_tracks: list[dict[str, Any]] = Field(default_factory=list)
    subtitles: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ResolverResult(BaseModel):
    id: str | None = None
    upstream_id: str | None = None
    resolve_engine: str | None = None
    engine_tag: str | None = None
    label: str | None = None
    success: bool = False
    error: str | None = None
    variants: list[Variant] = Field(default_factory=list)
    subtitles: list[dict[str, Any]] = Field(default_factory=list)
    dubs: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class SourceResponse(BaseModel):
    status: Literal["ok", "partial", "empty"]
    request: dict[str, Any]
    total_resolvers: int
    successful_resolvers: int
    failed_resolvers: int
    results: list[ResolverResult]
    message: str | None = None
