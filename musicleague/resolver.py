"""Keyless cross-platform music resolution for Music League."""

import asyncio
import html
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Dict
from urllib.parse import quote

import aiohttp
from red_commons.logging import getLogger

from .logic import (
    normalize_track_parts,
    parse_music_link,
    score_track_match,
    select_audio_version,
    select_best_track_match,
    split_video_title,
)


LOGGER = getLogger("red.brainscoop-cogs.musicleague.resolver")
HTTP_TIMEOUT_S = 10
HTTP_RETRIES = 2
GLOBAL_HTTP_CONCURRENCY = 4
DIRECT_CACHE_TTL_S = None
PARTIAL_CACHE_TTL_S = 24 * 60 * 60
NEGATIVE_CACHE_TTL_S = 60 * 60
# Bump when matching improves so earlier misses are retried immediately.
CACHE_VERSION = 4
USER_AGENT = (
    "BrainscoopMusicLeague/1.0 "
    "(https://github.com/danishduckling/Brainscoop-Cogs)"
)


def _next_data(html_text):
    match = re.search(
        r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    try:
        return json.loads(html.unescape(match.group(1)))
    except (json.JSONDecodeError, TypeError):
        return None


def _duration_seconds(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    parts = str(value).strip().split(":")
    try:
        if len(parts) == 1:
            return int(parts[0])
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    except ValueError:
        return None
    return None


def _artist_names(values):
    names = []
    for value in values or []:
        name = value.get("name") if isinstance(value, dict) else value
        if name and str(name) not in names:
            names.append(str(name))
    return names


def _fill_missing_metadata(source, candidate):
    filled = {}
    if not candidate:
        return filled
    for field in ("title", "album", "duration_s", "artwork_url"):
        if source.get(field) in (None, "") and candidate.get(field) not in (None, ""):
            source[field] = candidate[field]
            filled[field] = candidate[field]
    if not source.get("artists") and candidate.get("artists"):
        source["artists"] = list(candidate["artists"])
        filled["artists"] = list(candidate["artists"])
    return filled


class PoliteHttpClient:
    def __init__(self, session):
        self.session = session
        self.semaphore = asyncio.Semaphore(GLOBAL_HTTP_CONCURRENCY)
        self.host_locks = {}
        self.last_request = {}

    def _host_key(self, url):
        from urllib.parse import urlsplit

        return (urlsplit(url).hostname or "").lower()

    def _minimum_interval(self, host):
        return 1.05 if host == "musicbrainz.org" else 0.5

    async def _wait_for_host(self, host):
        lock = self.host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            interval = self._minimum_interval(host)
            delay = interval - (time.monotonic() - self.last_request.get(host, 0))
            if delay > 0:
                await asyncio.sleep(delay)
            self.last_request[host] = time.monotonic()

    async def request(self, method, url, **kwargs):
        host = self._host_key(url)
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.setdefault("User-Agent", USER_AGENT)
        headers.setdefault("Accept", "application/json, text/html;q=0.9, */*;q=0.5")
        last_error = None
        for attempt in range(HTTP_RETRIES + 1):
            await self._wait_for_host(host)
            try:
                async with self.semaphore:
                    async with self.session.request(
                        method,
                        url,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT_S),
                        **kwargs,
                    ) as response:
                        body = await response.text()
                        if response.status in {429, 500, 502, 503, 504} and attempt < HTTP_RETRIES:
                            await asyncio.sleep((attempt + 1) * 0.75)
                            continue
                        return response.status, body, str(response.url)
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                if attempt < HTTP_RETRIES:
                    await asyncio.sleep((attempt + 1) * 0.75)
        raise last_error or RuntimeError("HTTP request failed")

    async def json(self, method, url, **kwargs):
        status, body, final_url = await self.request(method, url, **kwargs)
        if status != 200:
            return status, None, final_url
        try:
            return status, json.loads(body), final_url
        except json.JSONDecodeError:
            LOGGER.warning("Invalid JSON returned by %s", self._host_key(url))
            return status, None, final_url


class SourceMetadataProvider:
    async def get(self, source_id):
        raise NotImplementedError

    async def search(self, metadata):
        raise NotImplementedError


class SpotifyMetadataProvider(SourceMetadataProvider):
    def __init__(self, http):
        self.http = http

    async def get(self, source_id):
        url = "https://open.spotify.com/embed/track/{}".format(quote(source_id))
        status, body, _ = await self.http.request("GET", url)
        if status != 200:
            return None
        data = _next_data(body)
        entity = None
        try:
            entity = data["props"]["pageProps"]["state"]["data"]["entity"]
        except (KeyError, TypeError):
            return None
        if not isinstance(entity, dict):
            return None
        artists = _artist_names(entity.get("artists"))
        duration_ms = entity.get("duration")
        artwork_url = None
        images = (entity.get("visualIdentity") or {}).get("image") or []
        if images:
            artwork_url = images[0].get("url")
        return {
            "spotify_id": source_id,
            "title": entity.get("title") or entity.get("name"),
            "artists": artists,
            "album": None,
            "duration_s": round(duration_ms / 1000) if duration_ms else None,
            "artwork_url": artwork_url,
            "video_type": None,
        }

    async def search(self, metadata):
        raise NotImplementedError("Spotify search is not a source-side provider")


class YouTubeMusicMetadataProvider(SourceMetadataProvider):
    def __init__(self, http):
        self.http = http

    async def get(self, source_id):
        try:
            from ytmusicapi import YTMusic
        except ImportError:
            LOGGER.error("ytmusicapi is unavailable; falling back for video %s", source_id)
            return await self._oembed(source_id)

        def fetch():
            # Unlike get_song, this returns every artist and the album.
            return YTMusic().get_watch_playlist(source_id, limit=2)

        try:
            task = asyncio.get_running_loop().run_in_executor(None, fetch)
            payload = await asyncio.wait_for(task, timeout=HTTP_TIMEOUT_S)
        except Exception:
            LOGGER.warning("ytmusicapi metadata lookup failed for %s", source_id, exc_info=True)
            return await self._oembed(source_id)
        track = next(
            (
                item
                for item in payload.get("tracks") or []
                if item.get("videoId") == source_id
            ),
            {},
        )
        thumbnails = track.get("thumbnail") or []
        metadata = {
            "ytm_video_id": source_id,
            "title": track.get("title"),
            "artists": _artist_names(track.get("artists")),
            "album": (track.get("album") or {}).get("name"),
            "duration_s": _duration_seconds(track.get("length")),
            "artwork_url": thumbnails[-1].get("url") if thumbnails else None,
            "video_type": track.get("videoType"),
            "source": "ytmusicapi",
        }
        if metadata["title"] and metadata["artists"] and metadata["duration_s"] is not None:
            return metadata
        return await self._oembed(source_id)

    async def _oembed(self, source_id):
        status, payload, _ = await self.http.json(
            "GET",
            "https://www.youtube.com/oembed",
            params={
                "format": "json",
                "url": "https://www.youtube.com/watch?v={}".format(source_id),
            },
        )
        if status != 200 or not isinstance(payload, dict):
            return None
        return {
            "ytm_video_id": source_id,
            "title": payload.get("title"),
            "artists": _artist_names([payload.get("author_name")]),
            "album": None,
            "duration_s": None,
            "artwork_url": payload.get("thumbnail_url"),
            "video_type": "UGC",
            "source": "youtube_oembed",
        }

    async def search(self, metadata, diagnostics=None):
        try:
            from ytmusicapi import YTMusic
        except ImportError:
            LOGGER.error("ytmusicapi is unavailable; YouTube Music search is disabled")
            if diagnostics is not None:
                diagnostics.update(
                    dependency="ytmusicapi",
                    dependency_status="unavailable",
                )
            return []
        parts = normalize_track_parts(
            metadata.get("title"), metadata.get("artists"), metadata.get("album")
        )
        query = "{} {}".format(parts["primary_artist"], parts["base_title"]).strip()
        if diagnostics is not None:
            diagnostics.update(
                dependency="ytmusicapi",
                dependency_status="available",
                query=query,
            )

        def fetch():
            return YTMusic().search(query, filter="songs")

        try:
            task = asyncio.get_running_loop().run_in_executor(None, fetch)
            results = await asyncio.wait_for(task, timeout=HTTP_TIMEOUT_S)
        except Exception:
            LOGGER.warning("ytmusicapi songs search failed for %r", query, exc_info=True)
            if diagnostics is not None:
                diagnostics["status"] = "search error"
            return []
        candidates = []
        for result in results or []:
            if result.get("videoId") is None:
                continue
            candidates.append(
                {
                    "ytm_video_id": result.get("videoId"),
                    "title": result.get("title"),
                    "artists": _artist_names(result.get("artists")),
                    "album": (result.get("album") or {}).get("name")
                    if isinstance(result.get("album"), dict)
                    else result.get("album"),
                    "duration_s": _duration_seconds(
                        result.get("duration_seconds")
                        or result.get("duration")
                    ),
                    "video_type": result.get("videoType"),
                }
            )
        if diagnostics is not None:
            diagnostics["result_count"] = len(results or [])
        return candidates


class SpotifyCounterpartProvider:
    async def get(self, metadata, diagnostics=None):
        raise NotImplementedError


class ListenBrainzSpotifyProvider(SpotifyCounterpartProvider):
    """MetaBrainz's keyless artist/title to Spotify ID lookup."""

    URL = "https://labs.api.listenbrainz.org/spotify-id-from-metadata/json"
    MAX_CANDIDATES = 5

    def __init__(self, http, spotify):
        self.http = http
        self.spotify = spotify

    async def get(self, metadata, diagnostics=None):
        if diagnostics is not None:
            diagnostics.setdefault("provider_details", {})
        artists = metadata.get("artists") or []
        title = re.sub(r"\s*[\[(][^)\]]*[\])]", "", str(metadata.get("title") or "")).strip()
        if not artists or not title:
            if diagnostics is not None:
                diagnostics["provider_details"]["listenbrainz"] = {
                    "status": "skipped: incomplete metadata"
                }
            return None
        params = {"artist_name": artists[0], "track_name": title, "release_name": ""}
        if diagnostics is not None:
            diagnostics["provider_details"]["listenbrainz"] = {
                "status": "searching",
                "query": dict(params),
            }
        status, payload, _ = await self.http.json(
            "GET",
            self.URL,
            params=params,
        )
        if status != 200 or not isinstance(payload, list):
            if diagnostics is not None:
                diagnostics["provider_details"]["listenbrainz"].update(
                    status=f"HTTP {status}" if status else "invalid response"
                )
            return None
        spotify_ids = [
            spotify_id
            for result in payload
            for spotify_id in result.get("spotify_track_ids") or []
        ]
        if diagnostics is not None:
            diagnostics["provider_details"]["listenbrainz"]["spotify_ids"] = list(
                spotify_ids
            )
            diagnostics["provider_details"]["listenbrainz"]["result_count"] = len(
                payload
            )
        for spotify_id in spotify_ids[: self.MAX_CANDIDATES]:
            candidate = await self.spotify.get(spotify_id)
            selected = select_best_track_match(metadata, [candidate]) if candidate else None
            if diagnostics is not None:
                diagnostics["candidates"].append(
                    {
                        "provider": "listenbrainz",
                        "candidate": dict(candidate) if candidate else None,
                        "score": score_track_match(metadata, candidate) if candidate else None,
                        "selected": bool(selected),
                    }
                )
            if selected:
                candidate["confidence"] = selected[1]
                return candidate
        return None


class MusicBrainzSpotifyProvider(SpotifyCounterpartProvider):
    def __init__(self, http, spotify):
        self.http = http
        self.spotify = spotify

    async def get(self, metadata, diagnostics=None):
        if diagnostics is not None:
            diagnostics.setdefault("provider_details", {})
        video_id = metadata.get("ytm_video_id")
        if not video_id:
            if diagnostics is not None:
                diagnostics["provider_details"]["musicbrainz"] = {
                    "status": "skipped: no YouTube video ID"
                }
            return None
        resource = "https://www.youtube.com/watch?v={}".format(video_id)
        if diagnostics is not None:
            diagnostics["provider_details"]["musicbrainz"] = {
                "status": "searching",
                "resource": resource,
            }
        status, payload, _ = await self.http.json(
            "GET",
            "https://musicbrainz.org/ws/2/url",
            params={"resource": resource, "inc": "recording-rels", "fmt": "json"},
        )
        if status != 200 or not isinstance(payload, dict):
            return None
        spotify_ids = []
        for relation in payload.get("relations") or []:
            recording = relation.get("recording")
            if not isinstance(recording, dict) or not recording.get("id"):
                continue
            _, detail, _ = await self.http.json(
                "GET",
                "https://musicbrainz.org/ws/2/recording/{}".format(recording["id"]),
                params={"inc": "url-rels+releases", "fmt": "json"},
            )
            if not isinstance(detail, dict):
                continue
            for linked in detail.get("relations") or []:
                resource_url = (linked.get("url") or {}).get("resource")
                match = re.match(
                    r"https://open\.spotify\.com/(?:intl-[^/]+/)?track/([A-Za-z0-9]+)",
                    str(resource_url or ""),
                )
                if match and match.group(1) not in spotify_ids:
                    spotify_ids.append(match.group(1))
            for release in (detail.get("releases") or [])[:3]:
                if not release.get("id"):
                    continue
                _, release_detail, _ = await self.http.json(
                    "GET",
                    "https://musicbrainz.org/ws/2/release/{}".format(
                        release["id"]
                    ),
                    params={"inc": "url-rels", "fmt": "json"},
                )
                if not isinstance(release_detail, dict):
                    continue
                for linked in release_detail.get("relations") or []:
                    resource_url = (linked.get("url") or {}).get("resource")
                    match = re.match(
                        r"https://open\.spotify\.com/(?:intl-[^/]+/)?track/"
                        r"([A-Za-z0-9]+)",
                        str(resource_url or ""),
                    )
                    if match and match.group(1) not in spotify_ids:
                        spotify_ids.append(match.group(1))
        candidates = []
        for spotify_id in spotify_ids:
            spotify_metadata = await self.spotify.get(spotify_id)
            if spotify_metadata:
                candidates.append(spotify_metadata)
        if diagnostics is not None:
            diagnostics["provider_details"]["musicbrainz"]["spotify_ids"] = list(
                spotify_ids
            )
            diagnostics["provider_details"]["musicbrainz"]["candidate_count"] = len(
                candidates
            )
        selected = select_best_track_match(metadata, candidates)
        if diagnostics is not None:
            for candidate in candidates:
                diagnostics["candidates"].append(
                    {
                        "provider": "musicbrainz",
                        "candidate": dict(candidate),
                        "score": score_track_match(metadata, candidate),
                        "selected": bool(
                            selected
                            and selected[0].get("spotify_id") == candidate.get("spotify_id")
                        ),
                    }
                )
        if selected is None:
            return None
        candidate, confidence = selected
        candidate["confidence"] = confidence
        return candidate


class SpotAPISpotifyProvider(SpotifyCounterpartProvider):
    MAX_CANDIDATES = 5

    def __init__(self, spotify):
        self.spotify = spotify
        self.catalogue = None
        self.lock = asyncio.Lock()

    async def close(self):
        async with self.lock:
            if self.catalogue is not None:
                await self.catalogue.close()
                self.catalogue = None

    async def _search(self, catalogue_type, query):
        async with self.lock:
            if self.catalogue is None:
                catalogue = catalogue_type()
                await catalogue.__aenter__()
                self.catalogue = catalogue
            return await self.catalogue.search(query, types="track", limit=self.MAX_CANDIDATES)

    async def get(self, metadata, diagnostics=None):
        if diagnostics is not None:
            diagnostics.setdefault("provider_details", {})
            diagnostics.setdefault("provider_statuses", {})
        parts = normalize_track_parts(
            metadata.get("title"), metadata.get("artists"), metadata.get("album")
        )
        if not parts["primary_artist"] or not parts["base_title"]:
            if diagnostics is not None:
                diagnostics["provider_details"]["spotapi"] = {
                    "status": "skipped: incomplete metadata"
                }
            return None
        try:
            from spotapi import Catalogue, SpotAPIError
        except ModuleNotFoundError as error:
            LOGGER.error("SpotAPI dependency is unavailable: %s", error)
            if diagnostics is not None:
                diagnostics["provider_statuses"]["spotapi"] = "unavailable"
                diagnostics["provider_details"]["spotapi"] = {
                    "status": "unavailable",
                    "error": "{}: {}".format(type(error).__name__, error),
                }
            return None
        except ImportError as error:
            LOGGER.error("SpotAPI dependency is unavailable: %s", error)
            if diagnostics is not None:
                diagnostics["provider_statuses"]["spotapi"] = "unavailable"
                diagnostics["provider_details"]["spotapi"] = {
                    "status": "unavailable",
                    "error": "{}: {}".format(type(error).__name__, error),
                }
            return None

        query = "{} {}".format(parts["primary_artist"], parts["base_title"])
        if diagnostics is not None:
            diagnostics["provider_details"]["spotapi"] = {
                "status": "searching",
                "query": query,
                "limit": self.MAX_CANDIDATES,
            }
        try:
            results = await asyncio.wait_for(self._search(Catalogue, query), timeout=HTTP_TIMEOUT_S)
        except (SpotAPIError, asyncio.TimeoutError):
            LOGGER.warning("SpotAPI Spotify search failed for %r", query, exc_info=True)
            if diagnostics is not None:
                diagnostics["provider_statuses"]["spotapi"] = "search error"
                diagnostics["provider_details"]["spotapi"]["status"] = "search error"
            return None

        candidates = []
        for track in results.tracks:
            if not re.fullmatch(r"[A-Za-z0-9]+", track.id):
                continue
            artists = track.artists.items if track.artists else []
            candidates.append(
                {
                    "spotify_id": track.id,
                    "title": track.name,
                    "artists": [artist.profile.name for artist in artists if artist.profile],
                    "album": track.album_of_track.name if track.album_of_track else None,
                    "duration_s": (
                        round(track.duration.total_milliseconds / 1000)
                        if track.duration is not None
                        else None
                    ),
                }
            )
        if diagnostics is not None:
            diagnostics["provider_details"]["spotapi"]["result_count"] = len(
                results.tracks
            )
            diagnostics["provider_details"]["spotapi"]["candidate_count"] = len(
                candidates
            )
        selected = select_best_track_match(metadata, candidates)
        if diagnostics is not None:
            for candidate in candidates:
                diagnostics["candidates"].append(
                    {
                        "provider": "spotapi",
                        "candidate": dict(candidate),
                        "score": score_track_match(metadata, candidate),
                        "selected": bool(
                            selected
                            and selected[0].get("spotify_id") == candidate.get("spotify_id")
                        ),
                    }
                )
        if selected is None:
            return None

        verified = await self.spotify.get(selected[0]["spotify_id"])
        verified_match = select_best_track_match(metadata, [verified]) if verified else None
        if verified_match is None:
            if diagnostics is not None:
                selected_id = selected[0].get("spotify_id")
                for item in diagnostics["candidates"]:
                    candidate = item.get("candidate") or {}
                    if (
                        item.get("provider") == "spotapi"
                        and candidate.get("spotify_id") == selected_id
                        and item.get("selected")
                    ):
                        item["selected"] = False
                        item["rejection"] = "Spotify embed verification failed"
            return None
        verified["confidence"] = min(selected[1], verified_match[1])
        return verified


class DeezerISRCProvider:
    def __init__(self, http):
        self.http = http

    async def enrich(self, metadata):
        query_parts = [
            metadata.get("artists", [""])[0] if metadata.get("artists") else "",
            metadata.get("title"),
        ]
        query = " ".join(part for part in query_parts if part)
        status, payload, _ = await self.http.json(
            "GET",
            "https://api.deezer.com/search",
            params={"q": query, "limit": 5},
        )
        if status != 200 or not isinstance(payload, dict):
            return None
        candidates = []
        for result in payload.get("data") or []:
            candidate = {
                "id": result.get("id"),
                "title": result.get("title"),
                "artists": _artist_names([result.get("artist", {}).get("name")]),
                "album": (result.get("album") or {}).get("title"),
                "duration_s": result.get("duration"),
            }
            if candidate["id"]:
                candidates.append(candidate)
        selected = select_best_track_match(metadata, candidates)
        if selected is None:
            return None
        candidate, _ = selected
        detail_status, detail, _ = await self.http.json(
            "GET", "https://api.deezer.com/track/{}".format(candidate["id"])
        )
        if detail_status == 200 and isinstance(detail, dict):
            return detail.get("isrc")
        return None


@dataclass
class ResolvedTrack:
    identity: Dict[str, Any]
    cache_is_direct: bool


class TrackResolver:
    def __init__(self):
        self.session = None
        self.http = None
        self.spotify = None
        self.youtube_music = None
        self.listenbrainz = None
        self.musicbrainz = None
        self.spotapi = None
        self.deezer = None

    async def _ensure_clients(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession()
            self.http = PoliteHttpClient(self.session)
            self.spotify = SpotifyMetadataProvider(self.http)
            self.youtube_music = YouTubeMusicMetadataProvider(self.http)
            self.listenbrainz = ListenBrainzSpotifyProvider(self.http, self.spotify)
            self.musicbrainz = MusicBrainzSpotifyProvider(self.http, self.spotify)
            self.spotapi = SpotAPISpotifyProvider(self.spotify)
            self.deezer = DeezerISRCProvider(self.http)

    async def close(self):
        try:
            if self.spotapi is not None:
                await self.spotapi.close()
        finally:
            if self.session is not None and not self.session.closed:
                await self.session.close()

    async def resolve(self, url, cache, force=False, diagnostics=None):
        await self._ensure_clients()
        parsed = await self._parse_and_follow_short_url(url)
        if diagnostics is not None:
            diagnostics["parsed"] = dict(parsed)
        if parsed.get("error"):
            return None, parsed["error"]

        source_key = "{}:{}".format(parsed["platform"], parsed["source_id"])
        if not force:
            cached = self._get_cache(cache, source_key)
            if cached is not None:
                return cached, None

        try:
            resolved = await self._resolve_parsed(parsed, diagnostics=diagnostics)
        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
            json.JSONDecodeError,
            KeyError,
            TypeError,
            ValueError,
            RuntimeError,
        ) as error:
            LOGGER.warning("Track resolver failed for %s", parsed["normalized_url"], exc_info=True)
            if diagnostics is not None:
                diagnostics["resolver_failure"] = {
                    "type": type(error).__name__,
                    "message": str(error),
                }
            resolved = self._fallback_identity(parsed)
        self._set_cache(cache, source_key, resolved)
        return resolved.identity, None

    async def _parse_and_follow_short_url(self, url):
        parsed = parse_music_link(url)
        if parsed.get("platform") != "spotify_short":
            return parsed
        try:
            status, _, final_url = await self.http.request(
                "GET", parsed["url"], allow_redirects=True
            )
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return {
                "error": "Could not verify that Spotify short link. "
                "Please submit a direct Spotify track link."
            }
        if status >= 400:
            return {
                "error": "Could not verify that Spotify short link. "
                "Please submit a direct Spotify track link."
            }
        parsed = parse_music_link(final_url)
        if parsed.get("platform") != "spotify":
            return {
                "error": "That Spotify short link does not lead to a Spotify track. "
                "Please submit a direct Spotify track link."
            }
        return parsed

    async def _resolve_parsed(self, parsed, diagnostics=None):
        if parsed["platform"] == "spotify_short":
            return self._fallback_identity(parsed)
        if parsed["platform"] == "spotify":
            source = await self.spotify.get(parsed["source_id"])
            if diagnostics is not None:
                diagnostics["resolution_direction"] = "spotify_to_youtube_music"
                diagnostics["source_metadata"] = dict(source) if source else None
                parts = normalize_track_parts(
                    (source or {}).get("title"),
                    (source or {}).get("artists"),
                    (source or {}).get("album"),
                )
                diagnostics["youtube_music_lookup"] = {
                    "status": "attempted",
                    "query": "{} {}".format(
                        parts["primary_artist"], parts["base_title"]
                    ).strip(),
                    "providers_not_applicable": {
                        "listenbrainz": "source is already Spotify",
                        "musicbrainz": "source is already Spotify",
                        "spotapi": "source is already Spotify",
                    },
                }
            if not source:
                identity = self._fallback_identity(parsed).identity
                return ResolvedTrack(identity, False)
            candidates = await self.youtube_music.search(
                source, diagnostics=diagnostics["youtube_music_lookup"]
                if diagnostics is not None
                else None
            )
            if diagnostics is not None:
                diagnostics["youtube_music_lookup"].update(
                    status="matched" if select_best_track_match(source, candidates) else (
                        "no accepted match" if candidates else "no candidates returned"
                    ),
                    candidate_count=len(candidates),
                    candidates=[dict(candidate) for candidate in candidates],
                )
                diagnostics["youtube_music_candidates"] = [
                    dict(candidate) for candidate in candidates
                ]
            selected = select_best_track_match(source, candidates)
            if selected:
                metadata_fills = _fill_missing_metadata(source, selected[0])
                if diagnostics is not None:
                    diagnostics["selected_candidate_metadata_fills"] = metadata_fills
            if diagnostics is not None:
                scored = []
                for candidate in candidates:
                    scored.append(
                        {
                            "candidate": dict(candidate),
                            "score": score_track_match(source, candidate),
                            "selected": bool(
                                selected and selected[0].get("ytm_video_id")
                                == candidate.get("ytm_video_id")
                            ),
                        }
                    )
                diagnostics["youtube_music_match_scores"] = scored
                diagnostics["youtube_music_selected"] = (
                    dict(selected[0]) if selected else None
                )
            spotify_id = parsed["source_id"]
            ytm_id = selected[0].get("ytm_video_id") if selected else None
            return ResolvedTrack(
                self._build_identity(
                    source,
                    spotify_id=spotify_id,
                    ytm_ids=[ytm_id] if ytm_id else [],
                    direct_confidence=selected[1] if selected else None,
                    resolved_via="spotify-embed+ytmusic" if selected else "spotify-embed",
                ),
                bool(ytm_id),
            )

        source = await self.youtube_music.get(parsed["source_id"])
        if diagnostics is not None:
            diagnostics["resolution_direction"] = "youtube_to_spotify"
            diagnostics["source_metadata"] = dict(source) if source else None
        if not source:
            identity = self._fallback_identity(parsed).identity
            return ResolvedTrack(identity, False)
        ytm_ids = [parsed["source_id"]]
        if source.get("source") != "youtube_oembed" and source.get("video_type") not in {
            "MUSIC_VIDEO_TYPE_ATV",
            "ATV",
        }:
            audio = await self._find_audio_version(
                source, diagnostics=diagnostics
            )
            if audio:
                if audio["ytm_video_id"] not in ytm_ids:
                    ytm_ids.insert(0, audio["ytm_video_id"])
                source.update(
                    title=audio["title"],
                    artists=audio["artists"],
                    album=audio["album"],
                    duration_s=audio["duration_s"],
                    video_type="MUSIC_VIDEO_TYPE_ATV",
                )

        spotify_diagnostics = None
        if diagnostics is not None:
            spotify_diagnostics = {
                "providers": [
                    {"provider": name, "status": "not attempted"}
                    for name in ("listenbrainz", "musicbrainz", "spotapi")
                ],
                "candidates": [],
                "provider_details": {},
                "provider_statuses": {},
            }
            diagnostics["spotify_lookup"] = spotify_diagnostics
        spotify_match, provider = await self._find_spotify(
            source, diagnostics=spotify_diagnostics
        )
        if spotify_match:
            metadata_fills = _fill_missing_metadata(source, spotify_match)
            if diagnostics is not None:
                diagnostics["selected_candidate_metadata_fills"] = metadata_fills
            source.update(
                {
                    "isrc": source.get("isrc"),
                }
            )
            return ResolvedTrack(
                self._build_identity(
                    source,
                    spotify_id=spotify_match.get("spotify_id"),
                    ytm_ids=ytm_ids,
                    direct_confidence=spotify_match.get("confidence"),
                    resolved_via="ytmusic+" + provider,
                ),
                True,
            )
        return ResolvedTrack(
            self._build_identity(
                source,
                spotify_id=None,
                ytm_ids=ytm_ids,
                direct_confidence=0.55,
                resolved_via="ytmusic",
            ),
            False,
        )

    async def _find_audio_version(self, source, diagnostics=None):
        if diagnostics is not None:
            diagnostics["audio_version_lookup"] = {"status": "attempted", "attempts": []}
        attempts = [source]
        split = split_video_title(source.get("title"))
        if split:
            # Uploads by other channels usually name the artist in the title.
            attempts.append(dict(source, artists=[split[0]], title=split[1]))
        for attempt in attempts:
            if diagnostics is not None:
                parts = normalize_track_parts(
                    attempt.get("title"), attempt.get("artists"), attempt.get("album")
                )
                attempt_diagnostic = {
                    "query": "{} {}".format(
                        parts["primary_artist"], parts["base_title"]
                    ).strip()
                }
                diagnostics["audio_version_lookup"]["attempts"].append(attempt_diagnostic)
            candidates = [
                candidate
                for candidate in await self.youtube_music.search(
                    attempt,
                    diagnostics=attempt_diagnostic if diagnostics is not None else None,
                )
                if candidate.get("video_type") in {"MUSIC_VIDEO_TYPE_ATV", "ATV"}
            ]
            audio = select_audio_version(attempt, candidates)
            if diagnostics is not None:
                attempt_diagnostic.update(
                    candidate_count=len(candidates),
                    candidates=[dict(candidate) for candidate in candidates],
                    selected=dict(audio) if audio else None,
                )
            if audio:
                if diagnostics is not None:
                    diagnostics["audio_version_lookup"]["status"] = "matched"
                return audio
        if diagnostics is not None:
            diagnostics["audio_version_lookup"]["status"] = "no accepted match"
        return None

    async def _find_spotify(self, source, diagnostics=None):
        providers = (
            ("listenbrainz", self.listenbrainz),
            ("musicbrainz", self.musicbrainz),
            ("spotapi", self.spotapi),
        )
        for name, provider in providers:
            if provider is None:
                if diagnostics is not None:
                    record = next(
                        item
                        for item in diagnostics["providers"]
                        if item["provider"] == name
                    )
                    record["status"] = "unavailable: provider not configured"
                continue
            if diagnostics is not None:
                record = next(
                    item
                    for item in diagnostics["providers"]
                    if item["provider"] == name
                )
                record["status"] = "attempted"
            try:
                match = (
                    await provider.get(source, diagnostics=diagnostics)
                    if diagnostics is not None
                    else await provider.get(source)
                )
            except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError):
                LOGGER.warning("%s Spotify lookup failed", name, exc_info=True)
                if diagnostics is not None:
                    record["status"] = "error"
                continue
            if diagnostics is not None:
                record["status"] = (
                    "matched"
                    if match
                    else diagnostics.get("provider_statuses", {}).get(
                        name, "no accepted match"
                    )
                )
                details = diagnostics["provider_details"].setdefault(name, {})
                if details.get("status") == "searching":
                    details["status"] = record["status"]
            if match:
                if diagnostics is not None:
                    record["candidate_id"] = (
                        match.get("spotify_id")
                        or match.get("ytm_video_id")
                    )
                    for remaining in diagnostics["providers"]:
                        if remaining["status"] == "not attempted":
                            remaining["status"] = (
                                "not used: previous provider matched"
                            )
                return match, name
        return None, None

    async def enrich_isrc(self, identity, cache=None):
        if identity.get("isrc"):
            return identity.get("isrc")
        await self._ensure_clients()
        try:
            isrc = await self.deezer.enrich(identity)
        except (aiohttp.ClientError, asyncio.TimeoutError, TypeError, ValueError):
            LOGGER.warning("ISRC enrichment failed for %r", identity.get("title"), exc_info=True)
            return None
        if isrc:
            identity["isrc"] = isrc
        return isrc

    def _build_identity(
        self,
        metadata,
        *,
        spotify_id,
        ytm_ids,
        direct_confidence,
        resolved_via,
    ):
        parts = normalize_track_parts(
            metadata.get("title"), metadata.get("artists"), metadata.get("album")
        )
        title = metadata.get("title") or "Unknown track"
        artists = metadata.get("artists") or ["Unknown artist"]
        album = metadata.get("album")
        video_ids = list(dict.fromkeys(video_id for video_id in ytm_ids if video_id))
        spotify_url = (
            "https://open.spotify.com/track/{}".format(spotify_id)
            if spotify_id
            else None
        )
        preferred_ytm_id = video_ids[0] if video_ids else None
        ytm_url = (
            "https://music.youtube.com/watch?v={}".format(preferred_ytm_id)
            if preferred_ytm_id
            else None
        )
        confidence = direct_confidence
        if confidence is None:
            confidence = 0.95 if metadata.get("duration_s") is not None else 0.45
        if metadata.get("source") == "youtube_oembed":
            confidence = min(confidence, 0.45)
        source_confidence = 0.95 if metadata.get("duration_s") is not None else 0.45
        if metadata.get("source") == "youtube_oembed":
            source_confidence = min(source_confidence, 0.45)
        return {
            "spotify_id": spotify_id,
            "ytm_video_ids": video_ids,
            "isrc": metadata.get("isrc"),
            "title": title,
            "artists": artists,
            "album": album,
            "duration_s": metadata.get("duration_s"),
            "version_flags": sorted(parts["version_flags"]),
            "base_key": parts["base_key"],
            "spotify_url": spotify_url,
            "ytm_url": ytm_url,
            "spotify_link_kind": "direct" if spotify_id else None,
            "ytm_link_kind": "direct" if preferred_ytm_id else None,
            "confidence": float(confidence),
            "source_confidence": float(source_confidence),
            "cross_platform_confidence": (
                float(direct_confidence) if direct_confidence is not None else None
            ),
            "resolved_via": resolved_via,
            "resolved_at": time.time(),
            "artwork_url": metadata.get("artwork_url"),
            "source_video_type": metadata.get("video_type"),
        }

    def _fallback_identity(self, parsed):
        platform = parsed.get("platform")
        source_id = parsed.get("source_id")
        if platform in {"spotify", "spotify_short"}:
            source = {
                "title": "Spotify track",
                "artists": [],
                "album": None,
                "duration_s": None,
                "source": "fallback",
            }
            identity = self._build_identity(
                source,
                spotify_id=source_id,
                ytm_ids=[],
                direct_confidence=0.25,
                resolved_via="fallback",
            )
        else:
            source = {
                "ytm_video_id": source_id,
                "title": "YouTube track",
                "artists": [],
                "album": None,
                "duration_s": None,
                "source": "fallback",
            }
            identity = self._build_identity(
                source,
                spotify_id=None,
                ytm_ids=[source_id] if source_id else [],
                direct_confidence=0.25,
                resolved_via="fallback",
            )
        return ResolvedTrack(identity, False)

    @staticmethod
    def _get_cache(cache, source_key):
        entry = cache.get(source_key)
        if not isinstance(entry, dict) or not isinstance(entry.get("identity"), dict):
            return None
        if entry.get("version") != CACHE_VERSION:
            return None
        expires_at = entry.get("expires_at")
        if expires_at is not None and expires_at <= time.time():
            return None
        return entry["identity"]

    @staticmethod
    def _set_cache(cache, source_key, resolved):
        identity = resolved.identity
        expires_at = None
        if not resolved.cache_is_direct:
            ttl = (
                PARTIAL_CACHE_TTL_S
                if identity.get("confidence", 0) >= 0.4
                else NEGATIVE_CACHE_TTL_S
            )
            expires_at = time.time() + ttl
        entry = {"identity": identity, "expires_at": expires_at, "version": CACHE_VERSION}
        cache[source_key] = entry
        spotify_id = identity.get("spotify_id")
        if spotify_id:
            cache["spotify:{}".format(spotify_id)] = entry
        for video_id in identity.get("ytm_video_ids") or []:
            cache["youtube:{}".format(video_id)] = entry


def identity_indexes(identity):
    keys = []
    if identity.get("spotify_id"):
        keys.append("spotify:{}".format(identity["spotify_id"]))
    keys.extend("youtube:{}".format(video_id) for video_id in identity.get("ytm_video_ids") or [])
    return keys
