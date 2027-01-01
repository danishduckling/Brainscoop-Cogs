from datetime import date, timedelta
from difflib import SequenceMatcher
from urllib.parse import parse_qs, urlencode, urlsplit
import re
import unicodedata


CATALOG_DURATION_TOLERANCE_S = 2
VIDEO_DURATION_TOLERANCE_S = 5
MATCH_MIN_SCORE = 0.85
MATCH_MIN_MARGIN = 0.05
# Official videos carry intros and outros, so their audio release can be much shorter.
OFFICIAL_VIDEO_EXTRA_S = 90
TITLE_WEIGHT = 0.5
ARTIST_WEIGHT = 0.35
ALBUM_WEIGHT = 0.15

VERSION_PATTERNS = {
    "live": r"\blive\b|[\[(]\s*at [^)\]]+[\])]|\s[-–—]\s*at\s[^-–—]+$",
    "acoustic": r"\bacoustic\b",
    "remix": r"\bremix(?:ed)?\b",
    "demo": r"\bdemo\b",
    "instrumental": r"\binstrumental\b",
    "karaoke": r"\bkaraoke\b",
    "cover": r"\bcover\b",
    "sped up": r"\bsped[\s-]*up\b",
    "slowed": r"\bslowed(?:\s+and\s+reverb)?\b|\bslo[- ]?mo\b",
    "reverb": r"\breverb\b",
    "session": r"\bsessions?\b",
    "unplugged": r"\bunplugged\b",
    "extended": r"\bextended(?: mix| version)?\b",
}

NON_VERSION_TAG_PATTERN = re.compile(
    r"\b(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?\b|"
    r"\bradio edit\b|\bmono\b|\bstereo\b|\bdeluxe(?: edition)?\b|"
    r"\bofficial(?: music)? (?:video|audio)\b|\blyrics?\b|\bvisuali[sz]er\b|"
    r"\bedits?\b",
    flags=re.IGNORECASE,
)


def parse_music_link(url):
    text = str(url or "").strip()
    uri_match = re.match(r"^spotify:track:([A-Za-z0-9]+)$", text, flags=re.IGNORECASE)
    if uri_match:
        track_id = uri_match.group(1)
        return {
            "url": text,
            "normalized_url": f"https://open.spotify.com/track/{track_id}",
            "platform": "spotify",
            "source_id": track_id,
            "error": None,
        }

    try:
        parsed = urlsplit(text)
    except ValueError:
        return {"error": "That music link is malformed."}
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() not in {"http", "https"} or not host:
        return {"error": "Enter a full HTTP or HTTPS Spotify or YouTube track link."}
    host = host[4:] if host.startswith("www.") else host
    path = parsed.path.rstrip("/") or "/"

    if host == "spotify.link":
        return {
            "url": text,
            "platform": "spotify_short",
            "source_id": None,
            "normalized_url": text,
            "error": None,
        }

    if host in {"open.spotify.com", "spotify.com"}:
        track_match = re.match(r"/(?:intl-[^/]+/)?track/([A-Za-z0-9]+)", path)
        if track_match:
            track_id = track_match.group(1)
            return {
                "url": text,
                "normalized_url": f"https://open.spotify.com/track/{track_id}",
                "platform": "spotify",
                "source_id": track_id,
                "error": None,
            }
        if re.match(r"/(?:intl-[^/]+/)?(?:album|playlist|artist)/", path):
            return {
                "error": "That is a Spotify album, playlist, or artist link. "
                "Please submit a single track link."
            }
        return {"error": "Please submit a Spotify track link, not a profile or page."}

    if host in {"youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}:
        query = parse_qs(parsed.query)
        video_id = None
        if host == "youtu.be":
            video_id = path.strip("/").split("/")[0]
        elif path.startswith("/watch"):
            video_id = query.get("v", [None])[0]
        else:
            match = re.match(r"/(?:shorts|live|embed)/([^/?]+)", path)
            video_id = match.group(1) if match else None
        if video_id and re.fullmatch(r"[\w-]{6,20}", video_id):
            return {
                "url": text,
                "normalized_url": f"https://music.youtube.com/watch?v={video_id}",
                "platform": "youtube",
                "source_id": video_id,
                "error": None,
            }
        if path.startswith(("/playlist", "/channel/", "/user/", "/@")) or query.get(
            "list"
        ):
            return {
                "error": "That is a YouTube playlist or channel link. "
                "Please submit a single track link."
            }
        return {"error": "Please submit a YouTube video or YouTube Music track link."}

    return {
        "error": "This resolver currently supports Spotify and YouTube track links."
    }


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


def normalize_comparison_text(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    characters = []
    latin_base = False
    for character in unicodedata.normalize("NFKD", text):
        if unicodedata.combining(character):
            if not latin_base:
                characters.append(character)
        else:
            characters.append(character)
            latin_base = unicodedata.name(character, "").startswith("LATIN ")
    text = unicodedata.normalize("NFKC", "".join(characters))
    text = "".join(
        character
        if character.isalnum() or character == "_" or unicodedata.category(character).startswith("M")
        else " "
        for character in text
    )
    return re.sub(r"\s+", " ", text).strip()


def extract_version_flags(*values):
    return {
        flag
        for flag, pattern in VERSION_PATTERNS.items()
        if any(re.search(pattern, str(value or ""), flags=re.IGNORECASE) for value in values)
    }


def _album_version_flags(album):
    flags = extract_version_flags(album)
    # "A Night at the Opera" or "Live Through This" do not make a track a live recording.
    if not re.search(
        r"\blive (?:at|from|in|on)\b|[\[(]\s*live\b|[-–—:]\s*live\b|^live$",
        str(album or ""),
        flags=re.IGNORECASE,
    ):
        flags.discard("live")
    return flags


def normalize_track_parts(title, artists=None, album=None):
    raw_title = unicodedata.normalize("NFKC", str(title or "")).strip()
    version_flags = extract_version_flags(raw_title) | _album_version_flags(album)
    artist_values = []
    if isinstance(artists, str):
        artist_values = [artists]
    elif artists:
        artist_values = [str(artist) for artist in artists if artist]

    featuring = re.search(
        r"\b(?:feat(?:uring)?|ft|with)\.?\s+(.+?)(?=$|[\])])",
        raw_title,
        flags=re.IGNORECASE,
    )
    if featuring:
        featured_names = re.split(
            r"\s*(?:,|&| and )\s*", featuring.group(1), flags=re.IGNORECASE
        )
        artist_values.extend(name.strip(" ()[]") for name in featured_names if name.strip())
        raw_title = (raw_title[: featuring.start()] + raw_title[featuring.end() :]).strip()
        raw_title = re.sub(r"\s*[\[(]\s*[\])]\s*", " ", raw_title).strip()

    base_title = re.sub(
        r"\s*[\[(][^)\]]*[\])]", " ", raw_title, flags=re.UNICODE
    )
    base_title = re.sub(
        r"\s*[-–—|:]\s*(?:"
        + "|".join(
            pattern
            for pattern in (
                r".*\b(?:live|acoustic|remix(?:ed)?|demo|instrumental|karaoke|cover|"
                r"sped[\s-]*up|slowed|reverb|session|unplugged|extended)\b.*",
                NON_VERSION_TAG_PATTERN.pattern,
            )
        )
        + r")\s*$",
        "",
        base_title,
        flags=re.IGNORECASE,
    )
    base_title = NON_VERSION_TAG_PATTERN.sub(" ", base_title)
    normalized_title = normalize_comparison_text(base_title)

    normalized_artists = []
    for artist in artist_values:
        for part in re.split(
            r"\s*(?:,|&| feat(?:uring)?\.?| ft\.?| with | and )\s*",
            str(artist).replace(" - Topic", ""),
            flags=re.IGNORECASE,
        ):
            normalized = normalize_comparison_text(part)
            if normalized and normalized not in normalized_artists:
                normalized_artists.append(normalized)
    if not normalized_artists:
        normalized_artists = [""]
    normalized_album = normalize_comparison_text(
        NON_VERSION_TAG_PATTERN.sub(" ", str(album or ""))
    )
    return {
        "base_title": normalized_title,
        "artists": artist_values,
        "normalized_artists": normalized_artists,
        "primary_artist": normalized_artists[0],
        "album_normalized": normalized_album,
        "version_flags": version_flags,
        "base_key": "{}|{}".format(normalized_title, normalized_artists[0]),
    }


def _text_similarity(first, second):
    first = normalize_comparison_text(first)
    second = normalize_comparison_text(second)
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    return SequenceMatcher(None, first, second).ratio()


def score_track_match(source, candidate, source_video_type=None, candidate_video_type=None):
    source_parts = normalize_track_parts(
        source.get("title"),
        source.get("artists") or source.get("artist"),
        source.get("album"),
    )
    candidate_parts = normalize_track_parts(
        candidate.get("title"),
        candidate.get("artists") or candidate.get("artist"),
        candidate.get("album"),
    )
    if source_parts["version_flags"] != candidate_parts["version_flags"]:
        return None

    video_types = {
        source_video_type,
        candidate_video_type,
        source.get("video_type"),
        candidate.get("video_type"),
        source.get("source_video_type"),
        candidate.get("source_video_type"),
    }
    has_non_atv = bool(
        video_types
        & {"MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_UGC", "OMV", "UGC"}
    )
    tolerance = VIDEO_DURATION_TOLERANCE_S if has_non_atv else CATALOG_DURATION_TOLERANCE_S
    source_duration = source.get("duration_s")
    candidate_duration = candidate.get("duration_s")
    if source_duration is None or candidate_duration is None:
        return None
    if abs(float(source_duration) - float(candidate_duration)) > tolerance:
        return None

    title_similarity = _text_similarity(
        source_parts["base_title"], candidate_parts["base_title"]
    )
    full_title_similarity = _text_similarity(source.get("title"), candidate.get("title"))
    title_similarity = max(title_similarity, full_title_similarity)
    source_artists = set(source_parts["normalized_artists"])
    candidate_artists = set(candidate_parts["normalized_artists"])
    artist_union = source_artists | candidate_artists
    artist_overlap = (
        len(source_artists & candidate_artists) / len(artist_union)
        if artist_union
        else 0.0
    )
    weighted_sum = TITLE_WEIGHT * title_similarity + ARTIST_WEIGHT * artist_overlap
    available_weight = TITLE_WEIGHT + ARTIST_WEIGHT
    album_similarity = 0.0
    if source_parts["album_normalized"] and candidate_parts["album_normalized"]:
        album_similarity = _text_similarity(
            source_parts["album_normalized"],
            candidate_parts["album_normalized"],
        )
        weighted_sum += ALBUM_WEIGHT * album_similarity
        available_weight += ALBUM_WEIGHT
    return weighted_sum / available_weight


def _same_recording_name(first, second):
    first_parts = normalize_track_parts(first.get("title"), first.get("artists"))
    second_parts = normalize_track_parts(second.get("title"), second.get("artists"))
    shared_artist = bool(
        set(first_parts["normalized_artists"]) & set(second_parts["normalized_artists"])
    )
    if (
        not shared_artist
        or first_parts["version_flags"] != second_parts["version_flags"]
    ):
        return False
    first_title = first_parts["base_title"]
    second_title = second_parts["base_title"]
    if first_title == second_title:
        return True

    first_duration = first.get("duration_s")
    second_duration = second.get("duration_s")
    if (
        first_duration is None
        or second_duration is None
        or abs(float(first_duration) - float(second_duration)) > CATALOG_DURATION_TOLERANCE_S
    ):
        return False
    longer_title, shorter_title = sorted(
        (first_title, second_title), key=len, reverse=True
    )
    first_album = normalize_comparison_text(first.get("album"))
    second_album = normalize_comparison_text(second.get("album"))
    longer_album, shorter_album = sorted(
        (first_album, second_album), key=len, reverse=True
    )
    return (
        longer_title.startswith(shorter_title + " from ")
        and bool(shorter_album)
        and shorter_album in longer_album
    )


def select_best_track_match(source, candidates):
    scored = []
    for candidate in candidates:
        score = score_track_match(source, candidate)
        if score is not None:
            scored.append((score, candidate))
    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored or scored[0][0] < MATCH_MIN_SCORE:
        return None
    if scored[0][0] >= 1.0:
        return scored[0][1], scored[0][0]
    # Single, album and remaster listings of one song are not competing answers.
    runner_up = max(
        (
            score
            for score, candidate in scored[1:]
            if not _same_recording_name(scored[0][1], candidate)
        ),
        default=0.0,
    )
    if scored[0][0] - runner_up < MATCH_MIN_MARGIN:
        return None
    return scored[0][1], scored[0][0]


def split_video_title(title):
    """Split an "Artist - Title" upload name, or return None."""
    match = re.match(r"^\s*(.+?)\s+[-–—]\s+(.+?)\s*$", str(title or ""))
    return (match.group(1), match.group(2)) if match else None


def select_audio_version(source, candidates):
    """Pick the catalog audio release behind a music video or user upload."""
    duration = source.get("duration_s")
    if duration is None:
        return None
    source_parts = normalize_track_parts(source.get("title"), source.get("artists"))
    official = source.get("video_type") in {"MUSIC_VIDEO_TYPE_OMV", "OMV"}
    max_shorter = OFFICIAL_VIDEO_EXTRA_S if official else VIDEO_DURATION_TOLERANCE_S
    matches = []
    for candidate in candidates:
        if candidate.get("duration_s") is None:
            continue
        parts = normalize_track_parts(
            candidate.get("title"), candidate.get("artists"), candidate.get("album")
        )
        difference = candidate["duration_s"] - duration
        if (
            parts["version_flags"] == source_parts["version_flags"]
            and parts["base_title"] == source_parts["base_title"]
            and set(parts["normalized_artists"]) & set(source_parts["normalized_artists"])
            and -max_shorter <= difference <= VIDEO_DURATION_TOLERANCE_S
        ):
            matches.append(candidate)
    # Search order reflects popularity; prefer it unless a length is nearly identical.
    close = [
        candidate
        for candidate in matches
        if abs(candidate["duration_s"] - duration) <= VIDEO_DURATION_TOLERANCE_S
    ]
    return (close or matches or [None])[0]


def classify_duplicate_submission(identity, existing_identity):
    identity = identity or {}
    existing_identity = existing_identity or {}
    if identity.get("spotify_id") and identity.get("spotify_id") == existing_identity.get(
        "spotify_id"
    ):
        return "exact", "same track"
    current_videos = set(identity.get("ytm_video_ids") or [])
    existing_videos = set(existing_identity.get("ytm_video_ids") or [])
    if current_videos & existing_videos:
        return "exact", "same track"
    if identity.get("isrc") and identity.get("isrc") == existing_identity.get("isrc"):
        return "exact", "same track"

    current_parts = normalize_track_parts(
        identity.get("title"), identity.get("artists"), identity.get("album")
    )
    existing_parts = normalize_track_parts(
        existing_identity.get("title"),
        existing_identity.get("artists"),
        existing_identity.get("album"),
    )
    try:
        identities_are_resolved = (
            float(identity.get("confidence", 1.0)) >= 0.4
            and float(existing_identity.get("confidence", 1.0)) >= 0.4
        )
    except (TypeError, ValueError):
        identities_are_resolved = False
    if (
        identities_are_resolved
        and current_parts["base_key"]
        and current_parts["base_key"] != "|"
        and current_parts["primary_artist"]
        and existing_parts["primary_artist"]
        and current_parts["base_key"] == existing_parts["base_key"]
    ):
        return "same_work", "different version of the same song"
    return None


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
    first_artist_key = normalize_comparison_text(first_artist)
    second_artist_key = normalize_comparison_text(second_artist)
    if first_artist_key and second_artist_key and first_artist_key != second_artist_key:
        return False
    if first == second:
        return True

    first_tokens = set(first.split())
    second_tokens = set(second.split())
    overlap = len(first_tokens & second_tokens) / len(first_tokens | second_tokens)
    ratio = SequenceMatcher(None, first, second).ratio()
    return ratio >= 0.9 and overlap >= 0.7


def get_playlist_links(song):
    identity = song.get("track_identity") or song
    spotify_url = identity.get("spotify_url")
    youtube_music_url = identity.get("ytm_url") or identity.get("youtube_music_url")
    candidates = [
        ("Listen on Spotify", spotify_url, "spotify", identity.get("spotify_link_kind")),
        ("Listen on YouTube Music", youtube_music_url, "youtube", identity.get("ytm_link_kind")),
    ]

    links = []
    seen_platforms = set()
    original = parse_music_link(song.get("original_url") or song.get("url") or "")
    for label, url, platform, kind in candidates:
        if original.get("platform") == platform:
            url = original["normalized_url"]
        elif kind != "direct" or parse_music_link(url).get("platform") != platform:
            continue
        if not isinstance(url, str) or any(character.isspace() for character in url):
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
        if platform not in seen_platforms:
            seen_platforms.add(platform)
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
        classified = (
            classify_duplicate_submission(identity, song.get("track_identity") or {})
            if isinstance(identity, dict)
            else None
        )
        if classified:
            return True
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
