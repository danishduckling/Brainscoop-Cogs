import json
import pathlib
import unittest


class GuildStatsDependenciesTests(unittest.TestCase):
    def test_plotly_version_supports_bundled_kaleido(self):
        info_path = pathlib.Path(__file__).parents[1] / "guildstats" / "info.json"
        with info_path.open(encoding="utf-8") as info_file:
            requirements = json.load(info_file)["requirements"]

        self.assertIn("plotly<6.1", requirements)
        self.assertIn("kaleido==0.1.0", requirements)


if __name__ == "__main__":
    unittest.main()
