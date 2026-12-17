# Repository guide

## What this repository contains

This repository contains independent Red Discord bot cogs for The Brain Scoop
community. Each cog is a top-level package that can be installed separately
through Red's Downloader; see the root `README.md` for install commands.

- `musicleague/` is the weekly music game. Its Discord commands, views, and
  scheduling live in `musicleague.py`; reusable pure logic is in `logic.py`.
- `restrictedaccess/` manages restricted roles, access requests, moderator
  review, and its persisted notice/ban schedule.
- `extendedmodlog/` is a locally maintained fork. Preserve its upstream
  attribution and license when changing it.
- `guildstats/` is a locally maintained fork. Preserve its upstream
  attribution and license when changing it.
- `tests/` contains the repository's `unittest` tests for pure cog logic.

## Adding or changing a cog

- Keep each cog independently installable and avoid coupling one cog to another.
- A new cog package should include `__init__.py` with an async `setup(bot)`
  function, its implementation module(s), and a package-level `info.json`.
- Keep reusable, framework-independent logic in a small module that can be
  tested without a running Discord bot.
- Update the root `README.md` install instructions and cog table for new cogs.
  Update the root `info.json` only for repository-wide metadata.
- For forks, retain upstream credits and licenses and document local changes.
- Store server-specific persistent settings with Red's `Config`; start and stop
  background loops in the cog lifecycle, and make scheduled state survive
  reloads when behavior depends on elapsed time.
- Persistent Discord views need stable custom IDs and must be registered again
  when the cog loads.
- Check permission, hierarchy, and error cases explicitly. Avoid broad exception
  handling and do not silently report an operation as successful when Discord
  rejects it.
- Keep user-provided content and mentions safe in bot messages; use
  `AllowedMentions` where a message should not trigger pings.
- If a cog stores user data, document it in `info.json` and implement Red's
  user-data export/deletion hooks where applicable.

## Style and validation

- Python formatting uses Black with a 99-character line length and Python 3.8
  target (`pyproject.toml`); isort uses the Black profile.
- Prefer focused tests for pure logic and run the narrowest relevant tests first:
  `python -m unittest tests.test_musicleague_logic` or
  `python -m unittest tests.test_restrictedaccess_logic`.
- Run all unit tests with `python -m unittest discover -s tests`.
- Check patches with `git diff --check`. Validate package and repository JSON
  metadata after editing it.
- Do not add dependencies unless the feature needs them. Preserve existing
  behavior outside the requested change and update directly related docs.
