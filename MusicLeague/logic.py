from datetime import date, timedelta
from difflib import SequenceMatcher
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit
import re


def normalize_music_url(url):
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or not host:
        return url.strip(), None

    host = host[4:] if host.startswith("www.") else host
    path = parsed.path.rstrip("/") or "/"

    if host in {"youtu.be", "youtube.com", "m.youtube.com", "music.youtube.com"}:
        video_id = None
        query = parse_qs(parsed.query)
        if host == "youtu.be":
            video_id = path.strip("/").split("/")[0]
        elif path.startswith("/watch"):
            video_id = query.get("v", [None])[0]
        else:
            match = re.match(r"/(?:shorts|live|embed)/([^/?]+)", path)
            if match:
                video_id = match.group(1)
        if video_id:
            normalized = f"https://music.youtube.com/watch?v={video_id}"
            return normalized, f"youtube:{video_id}"

    if host in {"open.spotify.com", "spotify.com"}:
        match = re.match(r"/(?:intl-[^/]+/)?track/([A-Za-z0-9]+)", path)
        if match:
            track_id = match.group(1)
            return f"https://open.spotify.com/track/{track_id}", f"spotify:{track_id}"

    if host in {"soundcloud.com", "www.soundcloud.com"}:
        clean_query = _meaningful_query(parsed.query)
        suffix = f"?{urlencode(clean_query)}" if clean_query else ""
        return f"https://{host}{path}{suffix}", f"url:{host}{path}"

    if host.endswith(".bandcamp.com") or host == "bandcamp.com":
        clean_query = _meaningful_query(parsed.query)
        suffix = f"?{urlencode(clean_query)}" if clean_query else ""
        return f"https://{host}{path}{suffix}", f"url:{host}{path}"

    clean_query = _meaningful_query(parsed.query)
    suffix = f"?{urlencode(clean_query)}" if clean_query else ""
    return f"{scheme}://{host}{path}{suffix}", f"url:{host}{path}"


def _meaningful_query(query):
    ignored = {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "si",
        "ref",
        "from",
        "feature",
    }
    pairs = parse_qs(query, keep_blank_values=True)
    return {
        key: values[-1]
        for key, values in pairs.items()
        if key.lower() not in ignored
    }


def normalize_track_identity(title, artist=None, album=None, duration=None):
    parts = [title]
    if artist:
        parts.append(artist)
    if album:
        parts.append(album)
    if duration:
        parts.append(str(duration))
    text = " ".join(str(part).strip() for part in parts if str(part).strip()).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_track_title(title, artist=None):
    text = str(title or "").strip()
    if not text or text.casefold().startswith(("track from ", "unknown track")):
        return ""

    variant_in_brackets = re.compile(
        r"\s*[\[(][^)\]]*\b(?:live|studio(?:\s+version)?|acoustic|"
        r"remaster(?:ed)?|remix|radio edit|extended mix|demo|cover|karaoke|"
        r"instrumental|official video|official audio|lyrics?|visuali[sz]er)"
        r"\b[^)\]]*[\])]",
        flags=re.IGNORECASE,
    )
    variant_suffix = re.compile(
        r"\s*[-–—|:]?\s*(?:live(?:\s+.*)?|studio(?:\s+version)?|"
        r"acoustic(?:\s+version)?|(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?|"
        r"remix|radio edit|extended mix|demo|"
        r"cover(?:\s+by\b.*)?|karaoke|instrumental|"
        r"official(?:\s+(?:music\s+)?(?:video|audio))|lyrics?|"
        r"visuali[sz]er)\s*$",
        flags=re.IGNORECASE,
    )
    previous = None
    while text != previous:
        previous = text
        text = variant_in_brackets.sub(" ", text)
        text = variant_suffix.sub("", text).strip()
        text = re.sub(r"\s+(?:feat(?:uring)?|ft)\.?\s+.*$", "", text, flags=re.I)

    words = re.sub(r"[^\w]+", " ", text.casefold(), flags=re.UNICODE)
    words = re.sub(r"\s+", " ", words).strip()
    artist_words = re.sub(
        r"[^\w]+",
        " ",
        str(artist or "").replace(" - Topic", "").casefold(),
        flags=re.UNICODE,
    )
    artist_words = re.sub(r"\s+", " ", artist_words).strip()
    if artist_words and words.startswith(f"{artist_words} "):
        words = words[len(artist_words) :].strip()
    elif artist_words and words.endswith(f" {artist_words}"):
        words = words[: -len(artist_words)].strip()
        words = re.sub(r"\bby$", "", words).strip()
    return words


def _similar_track_titles(
    first_title,
    second_title,
    first_artist=None,
    second_artist=None,
):
    first = normalize_track_title(first_title, first_artist)
    second = normalize_track_title(second_title, second_artist)
    if not first or not second:
        return False
    if first == second:
        return True

    first_tokens = set(first.split())
    second_tokens = set(second.split())
    overlap = len(first_tokens & second_tokens) / len(first_tokens | second_tokens)
    ratio = SequenceMatcher(None, first, second).ratio()
    return ratio >= 0.9 and overlap >= 0.7


def sanitize_resolver_url(url):
    parsed = urlsplit(url)
    sensitive_keys = {
        "access_token",
        "api_key",
        "auth",
        "authorization",
        "key",
        "password",
        "secret",
        "session",
        "share_token",
        "sig",
        "signature",
        "token",
    }
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in sensitive_keys
        and not key.lower().endswith(("_token", "_secret"))
    ]
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(query), "")
    )


def _canonical_platform_track_url(url, platform):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        hostname = (parsed.hostname or "").lower()
        normalized, identity = normalize_music_url(url)
    except ValueError:
        return None
    if parsed.scheme.lower() != "https" or not hostname or not identity:
        return None
    if platform == "spotify" and identity.startswith("spotify:"):
        if hostname == "spotify.com" or hostname.endswith(".spotify.com"):
            return normalized
    if (
        platform == "youtubeMusic"
        and identity.startswith("youtube:")
        and hostname == "music.youtube.com"
    ):
        return normalized
    return None


def get_songlink_metadata(payload, source_url):
    if not isinstance(payload, dict) or not isinstance(source_url, str):
        return {}

    entity_id = payload.get("entityUniqueId")
    if not isinstance(entity_id, str):
        return {}
    entities = payload.get("entitiesByUniqueId")
    if not isinstance(entities, dict):
        entities = {}
    entity = entities.get(entity_id)
    if not isinstance(entity, dict) or entity.get("type") != "song":
        return {}

    links_by_platform = payload.get("linksByPlatform")
    if not isinstance(links_by_platform, dict):
        links_by_platform = {}

    try:
        _, source_identity = normalize_music_url(source_url)
    except (TypeError, ValueError):
        return {}
    if not source_identity:
        return {}

    source_is_resolved = False
    for entry in links_by_platform.values():
        if not isinstance(entry, dict) or entry.get("entityUniqueId") != entity_id:
            continue
        url = entry.get("url")
        if not isinstance(url, str):
            continue
        try:
            parsed = urlsplit(url)
            _, linked_identity = normalize_music_url(url)
        except ValueError:
            continue
        if (
            parsed.scheme.lower() == "https"
            and parsed.hostname
            and linked_identity == source_identity
        ):
            source_is_resolved = True
            break
    if not source_is_resolved:
        return {}

    def platform_url(platform):
        entry = links_by_platform.get(platform)
        if not isinstance(entry, dict):
            return None
        linked_entity_id = entry.get("entityUniqueId")
        linked_entity = entities.get(linked_entity_id)
        if not isinstance(linked_entity, dict) or linked_entity.get("type") != "song":
            return None
        url = entry.get("url")
        if not isinstance(url, str):
            return None
        if len(url) > 2048:
            return None
        return _canonical_platform_track_url(url, platform)

    result = {
        "title": entity.get("title"),
        "artist": entity.get("artistName"),
        "album": entity.get("albumName"),
        "artwork_url": entity.get("thumbnailUrl"),
        "spotify_url": platform_url("spotify"),
        "youtube_music_url": platform_url("youtubeMusic"),
    }
    return {key: value for key, value in result.items() if value}


def get_playlist_links(song):
    original_url = song.get("original_url") or song.get("url")
    normalized_url = song.get("normalized_url") or song.get("url") or original_url
    try:
        _, original_identity = normalize_music_url(original_url or "")
    except ValueError:
        original_identity = None
    platform = song.get("platform")
    if original_identity and original_identity.startswith("spotify:"):
        platform = "spotify"
    elif original_identity and original_identity.startswith("youtube:"):
        platform = "youtube"

    spotify_url = song.get("spotify_url")
    youtube_music_url = song.get("youtube_music_url")
    candidates = []
    if platform == "spotify":
        spotify_url = (
            normalized_url
            if original_identity and original_identity.startswith("spotify:")
            else original_url
        )
        candidates.extend(
            (
                ("Listen on Spotify", spotify_url),
                ("Listen on YouTube Music", youtube_music_url),
            )
        )
    elif platform == "youtube":
        youtube_music_url = normalized_url if original_identity and original_identity.startswith("youtube:") else youtube_music_url
        candidates.extend(
            (
                ("Listen on YouTube Music", youtube_music_url),
                ("Listen on Spotify", spotify_url),
            )
        )
    else:
        candidates.extend(
            (
                ("Listen on Spotify", spotify_url),
                ("Listen on YouTube Music", youtube_music_url),
                ("Listen on source", original_url),
            )
        )

    links = []
    seen_urls = set()
    for label, url in candidates:
        if not isinstance(url, str) or any(character.isspace() for character in url):
            continue
        if label == "Listen on Spotify":
            url = _canonical_platform_track_url(url, "spotify")
        elif label == "Listen on YouTube Music":
            url = _canonical_platform_track_url(url, "youtubeMusic")
        if not url:
            continue
        try:
            parsed = urlsplit(url)
            hostname = parsed.hostname
        except ValueError:
            continue
        if parsed.scheme.lower() != "https" or not hostname:
            continue
        display_url = url.replace("(", "%28").replace(")", "%29")
        if len(display_url) > 700:
            continue
        normalized, identity = normalize_music_url(url)
        dedupe_key = identity or normalized.casefold()
        if dedupe_key not in seen_urls:
            seen_urls.add(dedupe_key)
            links.append((label, display_url))
    return links


def is_duplicate_submission(
    submissions,
    identity=None,
    normalized_url=None,
    title=None,
    artist=None,
):
    for song in submissions:
        if identity and song.get("identity") == identity:
            return True
        if normalized_url and song.get("normalized_url") == normalized_url:
            return True
        if normalized_url and song.get("url") == normalized_url:
            return True
        if title and _similar_track_titles(
            title,
            song.get("title"),
            artist,
            song.get("artist"),
        ):
            return True
    return False


def get_week_start_and_phase(local_date):
    days_since_sunday = (local_date.weekday() + 1) % 7
    week_start = local_date - timedelta(days=days_since_sunday)
    phase = "submissions" if local_date.weekday() in {6, 0, 1} else "voting"
    return week_start.isoformat(), phase


def get_round_scores(round_data):
    scores = {
        str(song["user_id"]): 0
        for song in round_data.get("submissions", [])
    }
    for voter_id, ballot in round_data.get("votes", {}).items():
        voter_id = str(voter_id)
        for song_user_id, points in ballot.items():
            if song_user_id in scores and song_user_id != voter_id:
                scores[song_user_id] += points
    return scores


def get_round_winners(round_data):
    scores = get_round_scores(round_data)
    highest_score = max(scores.values(), default=0)
    if highest_score == 0:
        return []
    return [
        int(user_id)
        for user_id, score in scores.items()
        if score == highest_score
    ]


def cast_vote(round_data, voter_id, song_number, points):
    submissions = round_data["submissions"]
    if song_number < 1 or song_number > len(submissions):
        return "Choose a song number from the current playlist.", None
    if points not in {1, 2, 3}:
        return "Each song can receive 1, 2, or 3 points.", None

    song_user_id = str(submissions[song_number - 1]["user_id"])
    voter_id = str(voter_id)
    if song_user_id == voter_id:
        return "You can't vote for your own submission.", None

    ballot = round_data.setdefault("votes", {}).setdefault(voter_id, {})
    existing_points = ballot.get(song_user_id, 0)
    total_points = sum(ballot.values()) - existing_points + points
    if total_points > 7:
        return "Your ballot cannot exceed 7 total points.", None

    ballot[song_user_id] = points
    if total_points == 7:
        return None, "Vote saved. Your ballot is complete (7/7)."
    return None, f"Vote saved. You have {total_points}/7 points allocated."


def remove_vote(round_data, voter_id, song_number):
    submissions = round_data["submissions"]
    if song_number < 1 or song_number > len(submissions):
        return "Choose a song number from the current playlist.", None

    song_user_id = str(submissions[song_number - 1]["user_id"])
    votes = round_data.setdefault("votes", {})
    ballot = votes.get(str(voter_id), {})
    if song_user_id not in ballot:
        return "You haven't voted for that song.", None

    del ballot[song_user_id]
    if not ballot:
        votes.pop(str(voter_id), None)
    total_points = sum(ballot.values())
    return None, f"Vote removed. You have {total_points}/7 points allocated."


def get_prompt_target_week(current_week_start):
    current_week = date.fromisoformat(current_week_start)
    return (current_week + timedelta(days=7)).isoformat()
