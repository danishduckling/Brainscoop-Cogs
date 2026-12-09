from datetime import date, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit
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


def is_duplicate_submission(submissions, identity=None, normalized_url=None):
    for song in submissions:
        if identity and song.get("identity") == identity:
            return True
        if normalized_url and song.get("normalized_url") == normalized_url:
            return True
        if normalized_url and song.get("url") == normalized_url:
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
