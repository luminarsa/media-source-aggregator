import os
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

from app.schemas import SourceRequest


def _first(*values: Any) -> Any:
    return next((v for v in values if v is not None and v != ""), None)


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else ([] if value is None else [value])


def _language_code(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip().lower().replace("_", "-")
    # Codec/container labels are not spoken languages.
    if value in {"hevc", "h265", "h.265", "avc", "h264", "h.264", "x265", "x264", "av1", "vp9", "vp8", "aac", "ac3", "eac3", "opus", "flac"}:
        return None
    aliases = {
        "english": "en", "eng": "en", "en-us": "en", "en-gb": "en",
        "spanish": "es", "french": "fr", "german": "de", "deutsch": "de",
        "portuguese": "pt", "português": "pt", "japanese": "ja",
        "korean": "ko", "italian": "it", "russian": "ru", "arabic": "ar",
        "hindi": "hi", "telugu": "te", "tamil": "ta", "kannada": "kn", "malayalam": "ml", "bengali": "bn", "chinese": "zh", "中文": "zh",
        "filipino": "fil", "indonesian": "id", "swedish": "sv",
        "dutch": "nl", "turkish": "tr", "thai": "th", "vietnamese": "vi",
    }
    return aliases.get(value, value.split("-", 1)[0])


def _http_url(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = urlsplit(value.strip())
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)
    except ValueError:
        return False

_MEDIA_EXTENSIONS = {
    ".m3u8": "hls", ".mpd": "dash", ".mp4": "mp4",
    ".m4v": "m4v", ".webm": "webm", ".mkv": "mkv",
}


def infer_media_type(url: Any, explicit: Any = None) -> str | None:
    """Infer the actual container/protocol from a URL before trusting generic labels."""
    if isinstance(url, str) and url.strip():
        try:
            parsed = urlsplit(url.strip())
            path = parsed.path.lower()
            for extension, media_type in _MEDIA_EXTENSIONS.items():
                if path.endswith(extension):
                    return media_type
            # Provider proxy endpoints sometimes hide the real media URL in a
            # query parameter. Inspect common URL-bearing parameters without
            # changing or unwrapping the URL that will be returned to the player.
            query = parse_qs(parsed.query, keep_blank_values=True)
            for key in ("url", "src", "file", "source", "link", "target"):
                for candidate in query.get(key, []):
                    candidate_path = urlsplit(candidate).path.lower()
                    for extension, media_type in _MEDIA_EXTENSIONS.items():
                        if candidate_path.endswith(extension):
                            return media_type
        except ValueError:
            pass
    value = str(explicit or "").strip().lower()
    aliases = {
        "m3u8": "hls", "mpegurl": "hls", "application/vnd.apple.mpegurl": "hls",
        "application/x-mpegurl": "hls", "mpd": "dash", "mpeg-dash": "dash",
        "application/dash+xml": "dash", "video/mp4": "mp4",
        "video/x-m4v": "m4v", "video/webm": "webm", "video/x-matroska": "mkv",
        "file": None, "video": None, "unknown": None, "auto": None,
    }
    if value in aliases:
        return aliases[value]
    if value in aliases:
        return aliases[value]
    return value if value in {"hls", "dash", "mp4", "m4v", "webm", "mkv"} else None


def media_variant_type(variant: dict[str, Any]) -> str | None:
    """Identify a stream format, including formats hidden behind known proxy URLs."""
    url = _first(variant.get("url"), variant.get("link"), variant.get("file"), variant.get("src"))
    media_type = infer_media_type(url, variant.get("type"))
    if media_type is not None:
        return media_type

    details = variant.get("url_details")
    details = details if isinstance(details, dict) else {}
    for candidate in (
        details.get("upstream_url"),
        details.get("original_url"),
        details.get("proxy_url"),
        variant.get("provider_proxy_url"),
        variant.get("proxy_url"),
        variant.get("resolver_proxy_url"),
    ):
        media_type = infer_media_type(candidate)
        if media_type is not None:
            return media_type
    return None


def is_supported_media_variant(variant: Any) -> bool:
    """Temporary MSA playback policy: expose HLS and MPEG-DASH only."""
    return isinstance(variant, dict) and media_variant_type(variant) in {"hls", "dash"}


def filter_normalized_result(result: dict[str, Any]) -> dict[str, Any]:
    """Filter playback variants without dropping their provider/resolver entry."""
    filtered = dict(result)
    variants = []
    for item in filtered.get("variants") or []:
        if not isinstance(item, dict) or not is_supported_media_variant(item):
            continue
        variant = dict(item)
        if not variant.get("type"):
            variant["type"] = media_variant_type(variant)
        variants.append(variant)
    filtered["variants"] = variants
    filtered["success"] = bool(variants) and bool(filtered.get("success", True))

    capabilities = filtered.get("capabilities")
    if isinstance(capabilities, dict):
        capabilities = dict(capabilities)
        formats = list(dict.fromkeys(v.get("type") for v in variants if v.get("type")))
        qualities = list(dict.fromkeys(v.get("quality") for v in variants if v.get("quality")))
        qualities.sort(key=_quality_rank, reverse=True)
        languages = []
        for variant in variants:
            for code in [variant.get("language_code"), *(variant.get("multi_languages") or [])]:
                if code and code not in languages:
                    languages.append(code)
            for track in variant.get("audio_tracks") or []:
                code = track.get("language_code") if isinstance(track, dict) else None
                if code and code not in languages:
                    languages.append(code)
        for dub in filtered.get("dubs") or []:
            code = dub.get("language_code") if isinstance(dub, dict) else None
            if code and code not in languages:
                languages.append(code)
        capabilities.update({
            "formats": formats,
            "qualities": qualities,
            "languages": languages,
            "has_english": "en" in languages,
            "has_subtitles": bool(filtered.get("subtitles")) or any(v.get("has_subtitles") for v in variants),
        })
        filtered["capabilities"] = capabilities
    return filtered


def _is_obvious_non_media_url(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    try:
        path = urlsplit(url).path.lower().rstrip("/")
    except ValueError:
        return False
    return any(path.endswith(marker) for marker in ("/slowdown", "/captcha", "/blocked", "/access-denied"))


def _is_provider_proxy_url(value: Any) -> bool:
    """Return True for a source/provider proxy endpoint, not a Lumina relay."""
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"}:
            return False
        host = (parsed.hostname or "").lower()
        # These are Lumina-owned resolver proxy hosts, never provider endpoints.
        if host in {"lumina-source-3.onrender.com", "movies-x8rr-d4zn.onrender.com"} or any(
            token in host for token in ("lumina", "vyla", "x8rr")
        ):
            return False
        return any(part.lower() == "proxy" for part in parsed.path.split("/") if part)
    except ValueError:
        return False


def describe_url(
    value: Any,
    headers: dict[str, Any] | None = None,
    resolver_proxy_url: Any = None,
    requires_proxy: bool = False,
    provider_proxy_url: Any = None,
) -> dict[str, Any]:
    """Describe direct and resolver-owned playback URLs without relaying media.

    MSA may unwrap a recognized ZXC wrapper to expose its direct upstream URL,
    but it also preserves the original resolver-owned proxy URL as a playback
    candidate. Proxy URLs are never generated or hosted by MSA.
    """
    original = value if isinstance(value, str) else None
    if not original:
        return {
            "original_url": original,
            "proxy_url": None,
            "resolver_proxy_url": None,
            "msa_proxy_url": None,
            "upstream_url": None,
            "requires_proxy": bool(requires_proxy),
            "playback_candidates": [],
            "url_kind": "missing",
        }

    base = os.getenv("ZXC_BASE_URL", "https://zxcstream-mirror.ai.studio").rstrip("/") + "/"
    raw = original.strip()
    absolute = urljoin(base, raw) if raw.startswith("/") else (raw if _http_url(raw) else None)
    parsed = urlsplit(absolute) if absolute else None
    is_zxc_wrapper = bool(
        parsed
        and parsed.hostname == urlsplit(base).hostname
        and parsed.path.rstrip("/") == "/api/stream/proxy"
    )

    upstream = None
    if is_zxc_wrapper and parsed:
        values = parse_qs(parsed.query, keep_blank_values=True).get("url", [])
        candidate = values[0] if values else None
        if _http_url(candidate):
            upstream = candidate

    explicit_proxy = resolver_proxy_url if isinstance(resolver_proxy_url, str) else None
    if explicit_proxy:
        explicit_proxy = explicit_proxy.strip()
        if explicit_proxy.startswith("/"):
            explicit_proxy = urljoin(base, explicit_proxy)
        if not _http_url(explicit_proxy):
            explicit_proxy = None

    # The provider may supply a direct media URL and a separate provider-owned
    # proxy URL. Preserve both exactly as supplied; never manufacture a proxy.
    supplied_provider_proxy = (
        provider_proxy_url.strip()
        if isinstance(provider_proxy_url, str) and _http_url(provider_proxy_url.strip())
        else None
    )
    url_is_provider_proxy = bool(
        absolute and not is_zxc_wrapper and _is_provider_proxy_url(absolute)
    )
    detected_provider_proxy = (
        explicit_proxy if explicit_proxy and _is_provider_proxy_url(explicit_proxy) else None
    )
    provider_proxy = supplied_provider_proxy or detected_provider_proxy
    proxy_url = absolute if is_zxc_wrapper else (provider_proxy or explicit_proxy)
    direct_url = upstream or (
        absolute if absolute and not is_zxc_wrapper and not url_is_provider_proxy else None
    )
    proxy_required = False if url_is_provider_proxy else bool(requires_proxy or is_zxc_wrapper)
    candidates = []
    # Preserve ZXC's own wrapper as its first candidate, as before. For
    # ordinary upstream providers, the direct URL is first and a separately
    # supplied provider proxy is retained as an alternate candidate.
    if proxy_url and (is_zxc_wrapper or (proxy_required and not provider_proxy)):
        candidates.append({"url": proxy_url, "kind": "resolver_proxy"})
    if direct_url:
        candidates.append({"url": direct_url, "kind": "direct"})
    if provider_proxy and provider_proxy != direct_url:
        candidates.append({"url": provider_proxy, "kind": "provider_proxy"})
    elif proxy_url and not is_zxc_wrapper and not provider_proxy and not proxy_required and proxy_url != direct_url:
        candidates.append({"url": proxy_url, "kind": "resolver_proxy"})
    elif url_is_provider_proxy and absolute:
        candidates.append({"url": absolute, "kind": "provider_proxy"})

    return {
        "original_url": original,
        "proxy_url": proxy_url,
        "provider_proxy_url": provider_proxy,
        "resolver_proxy_url": None if provider_proxy else proxy_url,
        # Compatibility field only: MSA never relays or serves media.
        "msa_proxy_url": None,
        "upstream_url": upstream,
        "requires_proxy": proxy_required,
        "playback_candidates": candidates,
        "url_kind": "zxc_proxy" if is_zxc_wrapper else (
            "direct" if direct_url else ("provider_proxy" if url_is_provider_proxy or provider_proxy else "unknown")
        ),
    }


def _normalize_track(item: Any, *, origin: str | None = None) -> Any:
    if not isinstance(item, dict):
        return item
    track = dict(item)
    url = _first(item.get("url"), item.get("link"), item.get("file"), item.get("src"))
    if url is not None:
        track_headers = item.get("request_headers") or item.get("headers")
        track_proxy = _first(
            item.get("resolver_proxy_url"), item.get("proxy_url"),
            item.get("proxyUrl"), item.get("playback_proxy_url"),
        )
        url_details = describe_url(
            url,
            track_headers if isinstance(track_headers, dict) else None,
            track_proxy,
            bool(item.get("requires_proxy") or item.get("proxy_required")),
        )
        track["url"] = url_details.get("upstream_url") or url
        track["url_details"] = url_details
    language = _first(
        item.get("language"), item.get("lang"), item.get("languageCode"),
        item.get("language_code"), item.get("langName"), item.get("name"),
    )
    if language is not None:
        track["language"] = language
        track["language_code"] = _language_code(language)
        track["language_name"] = _first(
            item.get("language_name"), item.get("languageName"),
            item.get("langName"), item.get("label"), language,
        )
    if origin:
        track["origin"] = origin
    return track


def _language_values(value: Any) -> list[str]:
    values = []
    for item in _as_list(value):
        if isinstance(item, dict):
            raw = _first(item.get("language"), item.get("lang"), item.get("code"),
                         item.get("languageCode"), item.get("label"), item.get("name"))
        else:
            raw = item
        code = _language_code(raw)
        if code and code not in values:
            values.append(code)
    return values


def infer_quality(*values: Any) -> str | None:
    """Normalize explicit quality or infer it from URL paths and labels."""
    import re

    tiers = (4320, 2160, 1440, 1080, 720, 576, 540, 480, 360, 240)
    for value in values:
        if value is None:
            continue
        text = str(value).strip().lower().replace(" ", "")
        if not text or text in {"auto", "unknown", "default", "watchout"}:
            continue
        if text in {"8k", "4320"}:
            return "4320p"
        if text in {"4k", "uhd", "2160"}:
            return "2160p"
        if text in {"2k", "qhd", "1440"}:
            return "1440p"
        if text in {"fullhd", "fhd"}:
            return "1080p"
        if text.isdigit() and int(text) in tiers:
            return f"{int(text)}p"

        candidate = text
        if text.startswith(("http://", "https://")):
            try:
                candidate = urlsplit(text).path.lower()
            except ValueError:
                candidate = text
        for alias, resolution in (("8k", 4320), ("4k", 2160), ("uhd", 2160),
                                  ("2k", 1440), ("qhd", 1440), ("fullhd", 1080)):
            if re.search(rf"(?<![a-z0-9]){alias}(?![a-z0-9])", candidate):
                return f"{resolution}p"
        match = re.search(
            r"(?<![0-9])(" + "|".join(map(str, tiers)) + r")(?:p)?(?![0-9])",
            candidate,
        )
        if match:
            return f"{match.group(1)}p"
    return None


def _quality_rank(value: Any) -> int:
    """Return a numeric resolution rank without assuming which tiers exist."""
    text = str(value or "").strip().lower().replace(" ", "")
    if not text:
        return 0
    aliases = (("4k", 2160), ("uhd", 2160), ("8k", 4320), ("2k", 1440), ("qhd", 1440), ("fullhd", 1080))
    for token, rank in aliases:
        if token in text:
            return rank
    import re
    match = re.search(r"(?<!\d)(\d{3,4})(?:p)?", text)
    return int(match.group(1)) if match else 0


def _variant(item: dict[str, Any], resolver_subtitles: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    url = _first(item.get("url"), item.get("link"), item.get("file"), item.get("src"))
    language = _first(item.get("lang"), item.get("language"))
    own_subtitles = [
        _normalize_track(x, origin="variant")
        for x in _as_list(item.get("subtitles")) if isinstance(x, dict)
    ]
    # Some resolver engines put their shared tracks directly on each variant.
    explicit_resolver_subtitles = [
        _normalize_track(x, origin="resolver")
        for x in _as_list(item.get("resolver_subtitles")) if isinstance(x, dict)
    ]
    inherited = resolver_subtitles or []
    resolver_tracks = _dedupe_tracks(explicit_resolver_subtitles + inherited)
    # Merge instead of using "own OR inherited": a variant can have both
    # variant-specific tracks and resolver-wide tracks.
    effective_subtitles = _dedupe_tracks(own_subtitles + resolver_tracks)
    audio_raw = _first(item.get("audio"), item.get("audioTracks"), item.get("audio_tracks"), [])
    multi_langs = _language_values(item.get("multiLangs"))
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    request_headers = item.get("request_headers") or item.get("headers") or metadata.get("request_headers") or metadata.get("headers")
    provider_proxy_url = _first(
        item.get("provider_proxy_url"), metadata.get("provider_proxy_url")
    )
    resolver_proxy_url = _first(
        item.get("resolver_proxy_url"), item.get("proxy_url"),
        item.get("proxyUrl"), item.get("playback_proxy_url"),
        metadata.get("resolver_proxy_url"), metadata.get("proxy_url"),
    )
    requires_proxy = bool(
        item.get("requires_proxy") or item.get("proxy_required")
        or metadata.get("requires_proxy") or metadata.get("proxy_required")
    )
    url_details = describe_url(
        url,
        request_headers if isinstance(request_headers, dict) else None,
        resolver_proxy_url,
        requires_proxy,
        provider_proxy_url,
    )
    playable_url = url_details.get("upstream_url") or url
    codec = _first(item.get("codec"), item.get("video_codec"), item.get("videoCodec"))
    if not codec and isinstance(language, str) and language.strip().lower() in {"hevc", "h265", "h.265", "avc", "h264", "h.264", "av1", "vp9"}:
        codec = language.strip()
        language = None
    media_type = infer_media_type(url, item.get("type")) or infer_media_type(url_details.get("upstream_url"))
    return {
        "url": playable_url,
        "proxy_url": url_details.get("proxy_url"),
        "provider_proxy_url": url_details.get("provider_proxy_url"),
        "resolver_proxy_url": url_details.get("resolver_proxy_url"),
        "requires_proxy": url_details.get("requires_proxy", False),
        "request_headers": request_headers if isinstance(request_headers, dict) else {},
        "url_details": url_details,
        "quality": _first(
            infer_quality(
                item.get("quality"), item.get("resolution"), item.get("height"),
                item.get("video_quality"), item.get("label"), item.get("name"),
                (item.get("metadata") or {}).get("label")
                    if isinstance(item.get("metadata"), dict) else None,
                url,
            ),
            item.get("quality"), item.get("resolution"), item.get("height"),
            item.get("video_quality"),
        ),
        "type": media_type,
        "codec": codec,
        "language": language,
        "language_name": _first(item.get("langName"), item.get("languageName")),
        "language_code": _language_code(language),
        "multi_languages": multi_langs,
        "audio_tracks": [
            _normalize_track(x, origin="variant_audio") for x in _as_list(audio_raw)
        ],
        "subtitles": own_subtitles,
        "resolver_subtitles": resolver_tracks,
        "available_subtitles": effective_subtitles,
        "has_subtitles": bool(effective_subtitles),
        "metadata": {k: v for k, v in item.items() if k not in {
            "url", "link", "file", "src", "quality", "resolution", "type", "lang",
            "language", "langName", "languageName", "height", "video_quality", "audio", "audioTracks",
            "audio_tracks", "subtitles", "resolver_subtitles",
        }},
    }


def normalize_result(raw: dict[str, Any]) -> dict[str, Any]:
    resolver_id = raw.get("id")
    subtitles = [
        _normalize_track(x, origin="resolver")
        for x in _as_list(raw.get("subtitles")) if isinstance(x, dict)
    ]
    variants = [
        _variant(x, subtitles)
        for x in _as_list(raw.get("links")) if isinstance(x, dict)
        and not _is_obvious_non_media_url(_first(x.get("url"), x.get("link"), x.get("file"), x.get("src")))
    ]
    if _first(raw.get("link"), raw.get("url")) and not variants:
        if not _is_obvious_non_media_url(_first(raw.get("link"), raw.get("url"))):
            variants = [_variant(raw, subtitles)]
    variants.extend(
        _variant(x, subtitles)
        for x in _as_list(raw.get("sources")) if isinstance(x, dict)
        and not _is_obvious_non_media_url(_first(x.get("url"), x.get("link"), x.get("file"), x.get("src")))
    )
    variants = [variant for variant in variants if is_supported_media_variant(variant)]
    variants.sort(key=lambda variant: _quality_rank(variant.get("quality")), reverse=True)
    dubs = [
        _normalize_track(x, origin="resolver_dub")
        for x in _as_list(raw.get("dubs")) if isinstance(x, dict)
    ]

    languages: list[str] = []
    for variant in variants:
        for code in [variant.get("language_code"), *variant.get("multi_languages", [])]:
            if code and code not in languages:
                languages.append(code)
        for track in variant.get("audio_tracks", []):
            code = track.get("language_code") if isinstance(track, dict) else None
            if code and code not in languages:
                languages.append(code)
    for dub in dubs:
        code = dub.get("language_code") if isinstance(dub, dict) else None
        if code and code not in languages:
            languages.append(code)

    known = {
        "id", "upstreamId", "resolveEngine", "engineTag", "label", "success",
        "error", "message", "link", "url", "links", "sources", "subtitles",
        "dubs", "type",
    }
    return {
        "id": resolver_id,
        "upstream_id": raw.get("upstreamId"),
        "resolve_engine": raw.get("resolveEngine"),
        "engine_tag": raw.get("engineTag"),
        "label": raw.get("label"),
        "success": bool(variants) and bool(raw.get("success", True)),
        "error": _first(raw.get("error"), raw.get("message")),
        "format": raw.get("type", raw.get("typeName")),
        "variants": [v for v in variants if not _is_obvious_non_media_url(v.get("url"))],
        "subtitles": subtitles,
        "dubs": dubs,
        "capabilities": {
            "languages": languages,
            "has_english": "en" in languages,
            "has_subtitles": bool(subtitles) or any(v["has_subtitles"] for v in variants),
            "qualities": sorted(
                dict.fromkeys(v["quality"] for v in variants if v["quality"]),
                key=_quality_rank, reverse=True,
            ),
            "formats": list(dict.fromkeys(v["type"] for v in variants if v["type"])),
        },
        "metadata": {k: v for k, v in raw.items() if k not in known},
    }


def _dedupe_tracks(tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate exact subtitle URLs while keeping distinct files for one language."""
    output, seen = [], set()
    for track in tracks:
        key = (track.get("url"), track.get("language_code"))
        if not track.get("url"):
            key = (None, track.get("id"), track.get("language_code"), len(output))
        if key in seen:
            continue
        seen.add(key)
        output.append(track)
    return output


def normalize_events(request: SourceRequest, events: list[dict[str, Any]]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    global_subtitles: list[dict[str, Any]] = []
    done = None

    for event in events:
        event_type = str(event.get("type", event.get("event", ""))).lower()
        if event_type == "done":
            done = event
            continue
        if event_type == "subtitles":
            payload = event.get("subtitles", event.get("tracks", event.get("data", [])))
            global_subtitles.extend(
                _normalize_track(x, origin="global")
                for x in _as_list(payload) if isinstance(x, dict)
            )
            continue

        payload = event.get("result")
        if not isinstance(payload, dict):
            payload = event.get("data") if isinstance(event.get("data"), dict) else event
        if event_type in {"result", "source", "resolver"} or any(
            key in payload for key in ("resolveEngine", "upstreamId", "links", "sources")
        ):
            results.append(normalize_result(payload))

    global_subtitles = _dedupe_tracks(global_subtitles)
    successful = sum(1 for item in results if item["success"])
    for item in results:
        item["variants"].sort(key=lambda variant: _quality_rank(variant.get("quality")), reverse=True)
    results.sort(
        key=lambda item: max((_quality_rank(v.get("quality")) for v in item["variants"]), default=0),
        reverse=True,
    )
    variants = [v for item in results for v in item["variants"]]
    english = [
        v for v in variants
        if v["language_code"] == "en" or "en" in v.get("multi_languages", [])
    ]

    # Subtitle events are independent of video resolver events. Build one
    # catalogue from every subtitle location, then offer its English tracks
    # alongside every English-capable video variant (movie or TV episode).
    # This intentionally does not require the subtitle and video to share a
    # resolver ID or to have appeared in the same NDJSON event.
    resolver_subtitles = [
        track
        for item in results
        for track in item["subtitles"]
    ]
    variant_subtitles = [
        track
        for variant in variants
        for track in (
            variant.get("subtitles", [])
            + variant.get("resolver_subtitles", [])
        )
    ]
    all_subtitles = _dedupe_tracks(
        resolver_subtitles + variant_subtitles + global_subtitles
    )
    english_subtitles = [
        track for track in all_subtitles
        if track.get("language_code") == "en"
    ]

    english_variant_ids = {id(variant) for variant in english}
    for variant in variants:
        # Keep variant/resolver-specific fields intact for diagnostics and
        # compatibility. Selectable tracks are paired at the language level:
        # English tracks accompany English-capable video variants only.
        if id(variant) in english_variant_ids:
            variant["available_subtitles"] = english_subtitles.copy()
        else:
            variant["available_subtitles"] = []
        variant["has_subtitles"] = bool(variant["available_subtitles"])

    for item in results:
        item["capabilities"]["has_subtitles"] = any(
            variant.get("has_subtitles") for variant in item["variants"]
        )

    return {
        "status": "empty" if not variants else ("ok" if successful == len(results) else "partial"),
        "request": request.model_dump(by_alias=True, exclude_none=True),
        "total_resolvers": len(results),
        "successful_resolvers": successful,
        "failed_resolvers": len(results) - successful,
        "total_variants": len(variants),
        "english_variants": len(english),
        "variants_with_subtitles": sum(1 for v in english if v["has_subtitles"]),
        "results": results,
        "subtitles": all_subtitles,
        "global_subtitles": global_subtitles,
        "subtitle_count": len(all_subtitles),
        "english_subtitles": [
            track for track in all_subtitles if track.get("language_code") == "en"
        ],
        "message": (
            "No resolver results were received." if not results
            else "No HLS or DASH streams were returned." if not variants
            else None
        ),
        "upstream_done": done,
    }
