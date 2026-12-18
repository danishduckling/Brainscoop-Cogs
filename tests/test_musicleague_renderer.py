import os
import unittest
from io import BytesIO

try:
    from PIL import Image
except ImportError:
    Image = None

from musicleague.image_renderer import MusicLeagueRenderer


@unittest.skipUnless(Image is not None, "Pillow is not installed")
class MusicLeagueRendererTests(unittest.TestCase):
    def setUp(self):
        asset_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "musicleague",
            "assets",
        )
        self.renderer = MusicLeagueRenderer(asset_dir)

    def read_png(self, buffer):
        self.assertIsNotNone(buffer)
        buffer.seek(0)
        return Image.open(buffer).copy()

    def test_standard_render_dimensions(self):
        cases = (
            ("render_brand_header", (), (1600, 520)),
            ("render_theme_artwork", ("Sunny week", "2026-01-04"), (1600, 700)),
            ("render_song_artwork", ({"title": "Song", "artist": "Artist"}, None), (1200, 400)),
            ("render_voting_progress", (6, 7), (1200, 260)),
            ("render_song_vote_indicator", ("Song", 2, 3), (1000, 220)),
            ("render_ballot", ([{"title": "Song", "artist": "Artist", "points": 3}], 7), (1200, 520)),
            ("render_winner", ({"title": "Song", "artist": "Artist", "score": 18}, None, "2026-01-04"), (1600, 900)),
            ("render_leaderboard", ([{"title": "Song", "artist": "Artist", "score": 18}], "2026-01-04"), (1400, 1100)),
            ("render_confirmation", ("success", "SONG ADDED", "Saved"), (1000, 280)),
            ("render_empty_state", ("NO RESULTS YET", "Still underway"), (1200, 600)),
        )
        for method_name, args, expected_size in cases:
            with self.subTest(method=method_name):
                buffer = getattr(self.renderer, method_name)(*args)
                image = self.read_png(buffer)
                self.assertEqual(image.size, expected_size)

    def test_transparent_graphics_preserve_alpha(self):
        for method_name, args in (
            ("render_voting_progress", (6, 7)),
            ("render_song_vote_indicator", ("Song", 2, 3)),
            ("render_ballot", ([], 7)),
            ("render_confirmation", ("success", "SONG ADDED", "Saved")),
            ("render_empty_state", ("EMPTY BALLOT", "Ready")),
        ):
            with self.subTest(method=method_name):
                buffer = getattr(self.renderer, method_name)(*args)
                image = self.read_png(buffer)
                self.assertEqual(image.mode, "RGBA")
                self.assertLess(
                    sum(1 for alpha in image.getchannel("A").getdata() if alpha == 0),
                    image.width * image.height,
                )

    def test_progress_handles_empty_and_full_ballots(self):
        empty = self.read_png(self.renderer.render_voting_progress(0, 7))
        full = self.read_png(self.renderer.render_voting_progress(7, 7))
        self.assertEqual(empty.size, (1200, 260))
        self.assertEqual(full.size, (1200, 260))


if __name__ == "__main__":
    unittest.main()
