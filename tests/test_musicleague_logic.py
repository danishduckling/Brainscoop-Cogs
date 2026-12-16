import unittest
from datetime import date

from MusicLeague.logic import (
    cast_vote,
    get_playlist_links,
    get_prompt_target_week,
    get_round_scores,
    get_round_winners,
    get_songlink_metadata,
    get_week_start_and_phase,
    is_duplicate_submission,
    normalize_music_url,
    normalize_track_identity,
    remove_vote,
    sanitize_resolver_url,
)


class WeeklyScheduleTests(unittest.TestCase):
    def test_submission_and_voting_days_share_sunday_week_start(self):
        expected = {
            date(2026, 1, 4): "submissions",
            date(2026, 1, 5): "submissions",
            date(2026, 1, 6): "submissions",
            date(2026, 1, 7): "voting",
            date(2026, 1, 8): "voting",
            date(2026, 1, 9): "voting",
            date(2026, 1, 10): "voting",
        }

        for local_date, phase in expected.items():
            with self.subTest(local_date=local_date):
                self.assertEqual(
                    get_week_start_and_phase(local_date),
                    ("2026-01-04", phase),
                )

    def test_sunday_starts_a_new_round(self):
        self.assertEqual(
            get_week_start_and_phase(date(2026, 1, 11)),
            ("2026-01-11", "submissions"),
        )


class URLNormalizationTests(unittest.TestCase):
    def test_youtube_urls_use_one_video_identity(self):
        urls = (
            "https://youtu.be/dQw4w9WgXcQ?si=tracking",
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ",
        )
        normalized = [normalize_music_url(url) for url in urls]
        self.assertTrue(all(identity == "youtube:dQw4w9WgXcQ" for _, identity in normalized))
        self.assertEqual(normalized[0][0], "https://music.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_spotify_track_tracking_parameters_are_removed(self):
        normalized, identity = normalize_music_url(
            "https://open.spotify.com/intl-de/track/4uLU6hMCjMI75M1A2tKUQC?si=abc&utm_source=copy-link"
        )
        self.assertEqual(normalized, "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC")
        self.assertEqual(identity, "spotify:4uLU6hMCjMI75M1A2tKUQC")

    def test_track_identity_preserves_artist_and_album_context(self):
        identity = normalize_track_identity(
            "Song",
            artist="Artist",
            album="Album",
            duration=180,
        )
        self.assertEqual(identity, "song artist album 180")

    def test_duplicate_submission_matches_normalized_url_or_track_identity(self):
        submissions = [
            {
                "identity": "spotify:track123",
                "normalized_url": "https://open.spotify.com/track/track123",
            }
        ]
        self.assertTrue(
            is_duplicate_submission(
                submissions,
                identity="spotify:track123",
                normalized_url="https://open.spotify.com/track/track123",
            )
        )
        self.assertTrue(
            is_duplicate_submission(
                submissions,
                identity="track:other",
                normalized_url="https://open.spotify.com/track/track123",
            )
        )

    def test_playlist_links_omit_original_when_it_duplicates_a_platform_link(self):
        spotify_song = {
            "platform": "spotify",
            "original_url": "https://open.spotify.com/track/abc123?si=tracking",
            "normalized_url": "https://open.spotify.com/track/abc123",
        }
        youtube_song = {
            "platform": "youtube",
            "original_url": "https://youtu.be/video123",
            "normalized_url": "https://music.youtube.com/watch?v=video123",
            "youtube_music_url": "https://music.youtube.com/watch?v=video123",
        }

        self.assertEqual(
            get_playlist_links(spotify_song),
            [("Listen on Spotify", "https://open.spotify.com/track/abc123")],
        )
        self.assertEqual(
            get_playlist_links(youtube_song),
            [("Listen on YouTube Music", "https://music.youtube.com/watch?v=video123")],
        )

    def test_native_platform_links_only_include_positive_cross_platform_matches(self):
        spotify_song = {
            "platform": "spotify",
            "original_url": "https://open.spotify.com/track/abc123",
            "normalized_url": "https://open.spotify.com/track/abc123",
            "youtube_music_url": "https://music.youtube.com/watch?v=video123",
        }
        youtube_song = {
            "platform": "youtube",
            "original_url": "https://youtu.be/video123",
            "normalized_url": "https://music.youtube.com/watch?v=video123",
            "spotify_url": "https://open.spotify.com/track/abc123",
        }

        self.assertEqual(
            get_playlist_links(spotify_song),
            [
                ("Listen on Spotify", "https://open.spotify.com/track/abc123"),
                ("Listen on YouTube Music", "https://music.youtube.com/watch?v=video123"),
            ],
        )
        self.assertEqual(
            get_playlist_links(youtube_song),
            [
                ("Listen on YouTube Music", "https://music.youtube.com/watch?v=video123"),
                ("Listen on Spotify", "https://open.spotify.com/track/abc123"),
            ],
        )

    def test_native_platform_links_omit_original_and_search_fallbacks(self):
        song = {
            "title": "Never Gonna Give You Up",
            "artist": "Rick Astley",
            "platform": "youtube",
            "original_url": "https://youtu.be/video123",
            "normalized_url": "https://music.youtube.com/watch?v=video123",
            "spotify_search_url": "https://open.spotify.com/search/Never+Gonna+Give+You+Up+Rick+Astley",
            "youtube_music_search_url": "https://music.youtube.com/search?q=Never+Gonna+Give+You+Up+Rick+Astley",
        }

        self.assertEqual(
            get_playlist_links(song),
            [("Listen on YouTube Music", "https://music.youtube.com/watch?v=video123")],
        )

    def test_non_native_original_is_kept_and_invalid_provider_links_are_omitted(self):
        song = {
            "original_url": "https://soundcloud.com/artist/song",
            "spotify_url": "https://open.spotify.com/track/abc123",
            "youtube_music_url": "https://example.com/song",
        }
        self.assertEqual(
            get_playlist_links(song),
            [
                ("Listen on Spotify", "https://open.spotify.com/track/abc123"),
                ("Listen on source", "https://soundcloud.com/artist/song"),
            ],
        )

    def test_playlist_links_skip_non_https_provider_links(self):
        song = {
            "original_url": "https://soundcloud.com/artist/song",
            "spotify_url": "https://open.spotify.com/track/abc123",
            "youtube_music_url": "http://music.youtube.com/watch?v=video123",
        }
        self.assertEqual(
            get_playlist_links(song),
            [
                ("Listen on Spotify", "https://open.spotify.com/track/abc123"),
                ("Listen on source", "https://soundcloud.com/artist/song"),
            ],
        )

    def test_songlink_metadata_requires_source_match_and_song_entities(self):
        payload = {
            "entityUniqueId": "SPOTIFY_SONG::track123",
            "entitiesByUniqueId": {
                "SPOTIFY_SONG::track123": {
                    "type": "song",
                    "title": "Track",
                    "artistName": "Artist",
                    "albumName": "Album",
                    "thumbnailUrl": "https://i.scdn.co/image/art",
                },
                "YOUTUBE_MUSIC_SONG::music123": {"type": "song"},
            },
            "linksByPlatform": {
                "spotify": {
                    "url": "https://open.spotify.com/track/track123",
                    "entityUniqueId": "SPOTIFY_SONG::track123",
                },
                "youtubeMusic": {
                    "url": "https://music.youtube.com/watch?v=music123",
                    "entityUniqueId": "YOUTUBE_MUSIC_SONG::music123",
                },
                "youtube": {
                    "url": "https://www.youtube.com/watch?v=video123",
                    "entityUniqueId": "SPOTIFY_SONG::track123",
                },
                "appleMusic": {"url": "javascript:alert(1)"},
            },
        }

        self.assertEqual(
            get_songlink_metadata(
                payload,
                "https://open.spotify.com/track/track123",
            ),
            {
                "title": "Track",
                "artist": "Artist",
                "album": "Album",
                "artwork_url": "https://i.scdn.co/image/art",
                "spotify_url": "https://open.spotify.com/track/track123",
                "youtube_music_url": "https://music.youtube.com/watch?v=music123",
            },
        )

    def test_songlink_metadata_rejects_source_mismatch(self):
        payload = {
            "entityUniqueId": "SPOTIFY_SONG::track123",
            "entitiesByUniqueId": {
                "SPOTIFY_SONG::track123": {"type": "song", "title": "Track"},
            },
            "linksByPlatform": {
                "spotify": {
                    "url": "https://open.spotify.com/track/anothertrack",
                    "entityUniqueId": "SPOTIFY_SONG::track123",
                },
            },
        }

        self.assertEqual(
            get_songlink_metadata(
                payload,
                "https://open.spotify.com/track/track123",
            ),
            {},
        )

    def test_variant_and_other_performer_titles_are_duplicates(self):
        submissions = [
            {
                "title": "Midnight Song (Live at Wembley)",
                "artist": "The Original Artist",
            }
        ]
        self.assertTrue(
            is_duplicate_submission(
                submissions,
                title="Midnight Song - Remastered 2011",
                artist="Different Performer",
            )
        )

    def test_distinct_titles_are_not_duplicates_by_title_similarity(self):
        submissions = [{"title": "Midnight Song", "artist": "Artist"}]
        self.assertFalse(
            is_duplicate_submission(
                submissions,
                title="A Completely Different Song",
                artist="Artist",
            )
        )

    def test_resolver_url_drops_credentials_from_query_strings(self):
        self.assertEqual(
            sanitize_resolver_url(
                "https://soundcloud.com/artist/track?token=private&si=tracking"
            ),
            "https://soundcloud.com/artist/track?si=tracking",
        )


class VotingTests(unittest.TestCase):
    def setUp(self):
        self.round_data = {
            "submissions": [
                {"user_id": 1},
                {"user_id": 2},
                {"user_id": 3},
                {"user_id": 4},
            ],
            "votes": {},
        }

    def test_rejects_self_vote_and_invalid_points(self):
        error, response = cast_vote(self.round_data, 1, 1, 2)
        self.assertEqual(error, "You can't vote for your own submission.")
        self.assertIsNone(response)

        error, response = cast_vote(self.round_data, 9, 1, 4)
        self.assertEqual(error, "Each song can receive 1, 2, or 3 points.")
        self.assertIsNone(response)
        self.assertEqual(self.round_data["votes"], {})

    def test_ballot_is_limited_to_seven_and_replacements_recalculate_total(self):
        for song_number, points in ((1, 3), (2, 3), (3, 1)):
            error, _ = cast_vote(self.round_data, 9, song_number, points)
            self.assertIsNone(error)

        error, response = cast_vote(self.round_data, 9, 3, 2)
        self.assertEqual(error, "Your ballot cannot exceed 7 total points.")
        self.assertIsNone(response)
        self.assertEqual(self.round_data["votes"]["9"]["3"], 1)

        error, response = cast_vote(self.round_data, 9, 1, 1)
        self.assertIsNone(error)
        self.assertEqual(response, "Vote saved. You have 5/7 points allocated.")

    def test_removing_last_vote_clears_the_ballot(self):
        cast_vote(self.round_data, 9, 2, 3)

        error, response = remove_vote(self.round_data, 9, 2)

        self.assertIsNone(error)
        self.assertEqual(response, "Vote removed. You have 0/7 points allocated.")
        self.assertNotIn("9", self.round_data["votes"])

    def test_rejects_votes_outside_the_playlist(self):
        error, response = cast_vote(self.round_data, 9, 0, 1)

        self.assertEqual(error, "Choose a song number from the current playlist.")
        self.assertIsNone(response)
        self.assertEqual(self.round_data["votes"], {})


class ScoringAndPromptTests(unittest.TestCase):
    def test_scores_ignore_self_votes_and_include_tied_winners(self):
        round_data = {
            "submissions": [{"user_id": 1}, {"user_id": 2}, {"user_id": 3}],
            "votes": {
                "1": {"1": 3, "2": 1},
                "8": {"1": 2, "2": 3, "unknown": 10},
                "9": {"3": 3},
                "10": {"1": 2},
            },
        }

        self.assertEqual(
            get_round_scores(round_data),
            {"1": 4, "2": 4, "3": 3},
        )
        self.assertEqual(get_round_winners(round_data), [1, 2])

    def test_unscored_round_has_no_winners(self):
        self.assertEqual(
            get_round_winners({"submissions": [{"user_id": 1}], "votes": {}}),
            [],
        )

    def test_previous_round_winner_prompt_targets_the_round_after_next(self):
        self.assertEqual(get_prompt_target_week("2026-01-11"), "2026-01-18")


if __name__ == "__main__":
    unittest.main()
