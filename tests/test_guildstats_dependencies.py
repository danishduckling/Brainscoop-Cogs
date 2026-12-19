import json
import pathlib
import unittest


class GuildStatsDependenciesTests(unittest.TestCase):
    def test_plotly_version_supports_modern_kaleido(self):
        info_path = pathlib.Path(__file__).parents[1] / "guildstats" / "info.json"
        with info_path.open(encoding="utf-8") as info_file:
            requirements = json.load(info_file)["requirements"]

        self.assertIn("plotly>=6.1", requirements)
        self.assertIn("kaleido>=1", requirements)
        self.assertIn("cairosvg", requirements)

        install_message = json.loads(info_path.read_text(encoding="utf-8"))["install_msg"]
        self.assertIn("installs the Plotly, Kaleido, CairoSVG", install_message)

    def test_icon_assets_are_svg_sources(self):
        data_path = pathlib.Path(__file__).parents[1] / "guildstats" / "data"
        names = (
            "#",
            "game",
            "globe",
            "graphic",
            "history",
            "home",
            "person",
            "query_stats",
            "sound",
            "trophy",
        )

        for name in names:
            with self.subTest(name=name):
                self.assertTrue((data_path / f"{name}.svg").is_file())
                self.assertFalse((data_path / f"{name}.png").exists())


if __name__ == "__main__":
    unittest.main()
