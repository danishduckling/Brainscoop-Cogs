#!/usr/bin/env python3
"""Probe unauthenticated music metadata providers used by Music League."""

import argparse
import asyncio
import importlib.util
import json
import re
import sys
from dataclasses import dataclass
from html import unescape
from pathlib import Path
from typing import Any, Dict, Iterable, Optional
from urllib.parse import urlencode

try:
    import aiohttp
except ImportError:
    print("aiohttp is required: install it before running this probe.", file=sys.stderr)
    raise


USER_AGENT = (
    "BrainscoopMusicLeagueProbe/1.0 "
    "(+https://github.com/danishduckling/Brainscoop-Cogs)"
)


@dataclass(frozen=True)
class ProbeTrack:
    title: str
    artist: str
    spotify_id: Optional[str]
    youtube_id: Optional[str]
    note: str = ""


TRACKS = (
    ProbeTrack(
        "Never Gonna Give You Up",
        "Rick Astley",
        "4uLU6hMCjMI75M1A2tKUQC",
        "dQw4w9WgXcQ",
        "classic catalog track",
    ),
    ProbeTrack(
        "Shape of You",
        "Ed Sheeran",
        None,
        "JGwWNGJdvx8",
        "featured guest-free pop track",
    ),
    ProbeTrack(
        "Smells Like Teen Spirit",
        "Nirvana",
        "5ghIJDpPoe3CfHMGu71E6T",
        "hTWKbfoikeg",
        "well-known music video",
    ),
    ProbeTrack(
        "Where Did You Sleep Last Night (Live)",
        "Nirvana",
        None,
        "hEMm7tRCLXw",
        "live / unplugged version",
    ),
    ProbeTrack(
        "Dreams - 2004 Remaster",
        "Fleetwood Mac",
        "0ofHAoxe9vBkTCp2UQIavz",
        "Y3ywicffOj4",
        "remaster",
    ),
    ProbeTrack(
        "Blinding Lights",
        "The Weeknd",
        "0VjIjW4GlUZAMYd2vXMi3b",
        "fHI8X4OXluQ",
        "modern pop track",
    ),
    ProbeTrack(
        "bad guy",
        "Billie Eilish",
        "2Fxmhks0bxGSBdJ92vM42m",
        "DyDfgMOUjCI",
        "punctuation / case",
    ),
    ProbeTrack(
        "Désolé (feat. Fatoumata Diawara)",
        "Gorillaz",
        None,
        None,
        "accented title and feat. artist",
    ),
    ProbeTrack(
        "Alors on danse",
        "Stromae",
        None,
        "VHoT4N43jK8",
        "non-English title",
    ),
    ProbeTrack(
        "Dynamite",
        "BTS",
        "4saklk6nie3yiGePpBwUoc",
        "gdZLi9oWNZg",
        "non-Latin artist and multi-artist catalog",
    ),
)


async def get_text(session: aiohttp.ClientSession, url: str, **kwargs) -> tuple:
    try:
        async with session.get(url, **kwargs) as response:
            text = await response.text()
            return response.status, text
    except (aiohttp.ClientError, asyncio.TimeoutError) as error:
        return None, f"{type(error).__name__}: {error}"


async def get_json(session: aiohttp.ClientSession, url: str, **kwargs) -> tuple:
    status, text = await get_text(session, url, **kwargs)
    if status != 200:
        return status, text
    try:
        return status, json.loads(text)
    except json.JSONDecodeError:
        return status, text


def first_values(value: Any, keys: Iterable[str]):
    wanted = set(keys)
    found: Dict[str, Any] = {}

    def visit(item):
        if len(found) == len(wanted):
            return
        if isinstance(item, dict):
            for key, child in item.items():
                folded = str(key).casefold()
                if folded in wanted and folded not in found:
                    found[folded] = child
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(value)
    return found


def meta_tags(html: str):
    result = {}
    pattern = re.compile(
        r"<meta\s+[^>]*(?:property|name)=[\"']([^\"']+)[\"'][^>]*"
        r"content=[\"']([^\"']*)[\"'][^>]*>|"
        r"<meta\s+[^>]*content=[\"']([^\"']*)[\"'][^>]*"
        r"(?:property|name)=[\"']([^\"']+)[\"'][^>]*>",
        re.IGNORECASE,
    )
    for match in pattern.finditer(html):
        key = match.group(1) or match.group(4)
        value = match.group(2) or match.group(3)
        if key:
            result[key.casefold()] = unescape(value)
    return result


def summarize_values(value):
    if isinstance(value, str):
        return value[:160]
    if isinstance(value, list):
        return value[:5]
    if isinstance(value, dict):
        return list(value)[:8]
    return value


async def probe_spotify(session, track: ProbeTrack):
    if not track.spotify_id:
        return {
            "oembed": {"status": None, "fields": {}},
            "page_meta": {"status": None, "fields": {}},
            "embed_next_data": {
                "status": None,
                "fields": {},
                "anonymous_token_found": False,
                "anonymous_token": None,
            },
        }
    url = f"https://open.spotify.com/track/{track.spotify_id}"
    oembed_status, oembed = await get_json(
        session, "https://open.spotify.com/oembed", params={"url": url}
    )
    oembed_result = {
        key: oembed.get(key)
        for key in ("title", "author_name", "thumbnail_url")
        if isinstance(oembed, dict) and oembed.get(key) is not None
    }

    page_status, page_html = await get_text(session, url)
    page_meta = meta_tags(page_html) if isinstance(page_html, str) else {}
    page_result = {
        key: page_meta[key]
        for key in (
            "og:title",
            "twitter:title",
            "og:description",
            "twitter:description",
            "music:duration",
            "music:musician",
        )
        if key in page_meta
    }

    embed_url = f"https://open.spotify.com/embed/track/{track.spotify_id}"
    embed_status, embed_html = await get_text(session, embed_url)
    embed_result = {}
    anonymous_token = None
    if isinstance(embed_html, str):
        next_match = re.search(
            r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
            embed_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if next_match:
            try:
                next_data = json.loads(unescape(next_match.group(1)))
            except json.JSONDecodeError:
                next_data = None
            if next_data is not None:
                values = first_values(
                    next_data,
                    {
                        "title",
                        "name",
                        "artists",
                        "duration",
                        "duration_ms",
                        "isrc",
                        "access_token",
                        "accesstoken",
                    },
                )
                embed_result = {
                    key: summarize_values(value) for key, value in values.items()
                }
                anonymous_token = values.get("access_token") or values.get("accesstoken")
        if not anonymous_token:
            token_match = re.search(
                r'["\'](?:accessToken|access_token)["\']\s*:\s*["\']([^"\']+)',
                embed_html,
                flags=re.IGNORECASE,
            )
            anonymous_token = token_match.group(1) if token_match else None

    return {
        "oembed": {"status": oembed_status, "fields": oembed_result},
        "page_meta": {"status": page_status, "fields": page_result},
        "embed_next_data": {
            "status": embed_status,
            "fields": embed_result,
            "anonymous_token_found": bool(anonymous_token),
            "anonymous_token": anonymous_token,
        },
    }


async def run_ytmusic(track: ProbeTrack):
    if importlib.util.find_spec("ytmusicapi") is None:
        return {
            "installed": False,
            "get_song": None,
            "search": None,
        }
    if not track.youtube_id:
        return {"installed": True, "get_song": None, "search": None}
    from ytmusicapi import YTMusic

    def work():
        client = YTMusic()
        query = f"{track.artist} {track.title}"
        result = {"installed": True}
        try:
            song = client.get_song(track.youtube_id)
            result["get_song"] = {
                "fields": {
                    key: summarize_values(song.get("videoDetails", {}).get(key))
                    for key in (
                        "videoId",
                        "title",
                        "author",
                        "lengthSeconds",
                        "channelId",
                    )
                },
                "streamingData": bool(song.get("streamingData")),
                "video_type": (
                    song.get("videoDetails", {}).get("musicVideoType")
                    or song.get("videoType")
                ),
            }
        except Exception as error:
            result["get_song"] = {
                "error": f"{type(error).__name__}: {error}",
            }
        try:
            hits = client.search(query, filter="songs")
            result["search"] = [
                {
                    "videoId": hit.get("videoId"),
                    "title": hit.get("title"),
                    "artists": hit.get("artists"),
                    "album": hit.get("album"),
                    "duration": hit.get("duration"),
                    "resultType": hit.get("resultType"),
                    "videoType": hit.get("videoType"),
                }
                for hit in hits[:3]
            ]
        except Exception as error:
            result["search"] = {
                "error": f"{type(error).__name__}: {error}",
            }
        return result

    return await asyncio.get_running_loop().run_in_executor(None, work)


async def probe_musicbrainz(session, track: ProbeTrack):
    if not track.youtube_id:
        return {"status": None, "relations": [], "spotify_urls": []}
    resource = f"https://www.youtube.com/watch?v={track.youtube_id}"
    params = urlencode(
        {
            "resource": resource,
            "inc": "recording-rels",
            "fmt": "json",
        },
        safe="+",
    )
    status, payload = await get_json(
        session,
        f"https://musicbrainz.org/ws/2/url?{params}",
        headers={"User-Agent": USER_AGENT},
    )
    spotify_urls = []
    relationships = []
    if isinstance(payload, dict):
        relations = payload.get("relations", [])
        for relation in relations:
            relation_target = relation.get("recording") or relation.get("release")
            relationships.append(
                {
                    "type": relation.get("type"),
                    "target": relation_target.get("title")
                    if isinstance(relation_target, dict)
                    else None,
                }
            )
            if isinstance(relation_target, dict):
                recording_id = relation_target.get("id")
                if recording_id:
                    await asyncio.sleep(1.05)
                    detail_status, detail = await get_json(
                        session,
                        f"https://musicbrainz.org/ws/2/recording/{recording_id}",
                        params={"inc": "url-rels", "fmt": "json"},
                        headers={"User-Agent": USER_AGENT},
                    )
                    if detail_status == 200 and isinstance(detail, dict):
                        for nested in detail.get("relations", []):
                            nested_url = nested.get("url", {}).get("resource")
                            if nested_url and "open.spotify.com" in nested_url:
                                spotify_urls.append(nested_url)
    return {
        "status": status,
        "relations": relationships[:5],
        "spotify_urls": spotify_urls[:5],
    }


async def probe_anonymous_spotify_search(session, token: Optional[str], track: ProbeTrack):
    if not token:
        return {"skipped": "no anonymous token exposed"}
    status, payload = await get_json(
        session,
        "https://api.spotify.com/v1/search",
        params={
            "q": f"{track.artist} {track.title}",
            "type": "track",
            "limit": 3,
        },
        headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
    )
    return {
        "status": status,
        "candidate_ids": [
            item.get("id")
            for item in (
                payload.get("tracks", {}).get("items", [])
                if isinstance(payload, dict)
                else []
            )
        ],
    }


async def probe_verification_services(session, track: ProbeTrack):
    query = f"{track.artist} {track.title}"
    deezer_status, deezer = await get_json(
        session,
        "https://api.deezer.com/search",
        params={"q": query, "limit": 3},
    )
    deezer_results = []
    deezer_detail = None
    if isinstance(deezer, dict):
        deezer_results = [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "artist": item.get("artist", {}).get("name"),
                "album": item.get("album", {}).get("title"),
                "duration": item.get("duration"),
            }
            for item in deezer.get("data", [])[:3]
        ]
        if deezer_results:
            detail_status, detail = await get_json(
                session, f"https://api.deezer.com/track/{deezer_results[0]['id']}"
            )
            if isinstance(detail, dict):
                deezer_detail = {
                    "status": detail_status,
                    "isrc": detail.get("isrc"),
                    "duration": detail.get("duration"),
                }
            else:
                deezer_detail = {"status": detail_status, "fields": {}}

    itunes_status, itunes = await get_json(
        session,
        "https://itunes.apple.com/search",
        params={"term": query, "entity": "song", "limit": 3},
    )
    itunes_results = []
    if isinstance(itunes, dict):
        itunes_results = [
            {
                "trackId": item.get("trackId"),
                "title": item.get("trackName"),
                "artist": item.get("artistName"),
                "album": item.get("collectionName"),
                "duration_ms": item.get("trackTimeMillis"),
                "isrc": item.get("isrc"),
            }
            for item in itunes.get("results", [])[:3]
            if "trackName" in item
        ]

    return {
        "deezer_search": {"status": deezer_status, "results": deezer_results},
        "deezer_detail": deezer_detail,
        "itunes_search": {"status": itunes_status, "results": itunes_results},
    }


async def probe(args):
    timeout = aiohttp.ClientTimeout(total=args.timeout)
    headers = {"User-Agent": USER_AGENT}
    results = []
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for index, track in enumerate(TRACKS, start=1):
            print(f"[{index}/{len(TRACKS)}] {track.artist} — {track.title}", flush=True)
            spotify = await probe_spotify(session, track)
            ytmusic = await run_ytmusic(track)
            musicbrainz = await probe_musicbrainz(session, track)
            verification = await probe_verification_services(session, track)
            token_result = (
                await probe_anonymous_spotify_search(
                    session,
                    spotify["embed_next_data"]["anonymous_token"],
                    track,
                )
                if args.try_anonymous_spotify_token
                else {"skipped": "pass --try-anonymous-spotify-token to test"}
            )
            row = {
                "track": {
                    "title": track.title,
                    "artist": track.artist,
                    "note": track.note,
                    "spotify_id": track.spotify_id,
                    "youtube_id": track.youtube_id,
                },
                "spotify": {
                    "oembed": spotify["oembed"],
                    "page_meta": spotify["page_meta"],
                    "embed_next_data": {
                        key: value
                        for key, value in spotify["embed_next_data"].items()
                        if key != "anonymous_token"
                    },
                },
                "ytmusicapi": ytmusic,
                "musicbrainz": musicbrainz,
                "verification": verification,
                "anonymous_spotify_search": token_result,
            }
            results.append(row)
            if args.output:
                Path(args.output).write_text(
                    json.dumps(results, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            print(
                "  spotify:",
                spotify["oembed"]["status"],
                spotify["page_meta"]["status"],
                spotify["embed_next_data"]["status"],
                "| ytm:",
                "missing"
                if not ytmusic.get("installed")
                else "ok" if ytmusic.get("get_song") else "no",
                "| mb:",
                musicbrainz["status"],
                "| deezer:",
                verification["deezer_search"]["status"],
                "| itunes:",
                verification["itunes_search"]["status"],
                flush=True,
            )
            await asyncio.sleep(args.musicbrainz_interval)
    youtube_sources = [
        row
        for row in results
        if row["track"].get("youtube_id")
    ]
    direct_youtube_to_spotify = [
        row for row in youtube_sources if row["musicbrainz"].get("spotify_urls")
    ]
    summary = {
        "youtube_sources_probed": len(youtube_sources),
        "youtube_to_spotify_direct": len(direct_youtube_to_spotify),
        "youtube_to_spotify_search": (
            len(youtube_sources) - len(direct_youtube_to_spotify)
        ),
        "spotify_embed_metadata": sum(
            bool(row["spotify"]["embed_next_data"].get("fields"))
            for row in results
        ),
        "deezer_searches_working": sum(
            row["verification"]["deezer_search"].get("status") == 200
            for row in results
        ),
        "itunes_searches_working": sum(
            row["verification"]["itunes_search"].get("status") == 200
            for row in results
        ),
        "anonymous_spotify_search_working": sum(
            row["anonymous_spotify_search"].get("status") == 200
            for row in results
        ),
    }
    print("\nProbe summary:", json.dumps(summary, ensure_ascii=False), flush=True)
    if args.output:
        Path(args.output).write_text(
            json.dumps(
                {"summary": summary, "tracks": results},
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    return results


def parser():
    result = argparse.ArgumentParser()
    result.add_argument(
        "--output",
        default=str(Path(__file__).with_name("probe-output.json")),
        help="JSON output path",
    )
    result.add_argument("--timeout", type=float, default=15.0)
    result.add_argument("--musicbrainz-interval", type=float, default=1.05)
    result.add_argument(
        "--try-anonymous-spotify-token",
        action="store_true",
        help="Test an embed-page token against Spotify search (default: off)",
    )
    return result


if __name__ == "__main__":
    try:
        asyncio.run(probe(parser().parse_args()))
    except KeyboardInterrupt:
        raise SystemExit(130)
