from datetime import date, timedelta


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
