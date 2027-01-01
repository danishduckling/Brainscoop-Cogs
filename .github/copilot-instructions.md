# Repository guide

## Working efficiently and maintaining knowledge

- Read this guide and the relevant part of `README.md` before exploring.
  Treat documented architecture as established context unless evidence suggests
  it is outdated; verify task-specific behavior in the relevant code.
- Use the file map below to narrow exploration. Avoid broad repository scans
  and repeatedly rediscovering documented facts; inspect only the files and
  dependencies relevant to the task. Check documented commands before looking
  for other build, test, or environment information.
- Treat documentation maintenance as part of completing development work.
  Update existing documentation when significant architecture or behavior
  changes, or when you verify useful reasoning, pitfalls, or constraints.
  Correct stale information; record durable knowledge, not temporary findings.
  Distinguish verified facts from assumptions and unresolved questions.
- Keep Copilot-specific guidance here and user-facing installation and command
  information in `README.md`. Prefer updating an existing file to adding one.

## Branching and delivery

- Never develop, commit, or push changes directly to `main`. Before the first
  edit in any development task, check `git status --short` and the current
  branch. If the work is on `main`, create a focused branch with
  `git switch -c <type>/<short-kebab-description>`.
- Use `feature/` for new behavior, `fix/` for defects, `docs/` for
  documentation-only changes, `update/` for upstream/fork updates, and `chore/`
  for maintenance. If a suitable non-`main` task branch already exists, use it
  instead of creating another branch.
- Keep one coherent request per branch. Preserve pre-existing work and never
  reset, rebase, pull, merge, or switch away from dirty work unless the user
  explicitly requests it. If unrelated changes are present, branch without
  altering them and limit edits to the task.
- Do not commit or push merely because validation passes; do so only when the
  user asks. Push the feature branch, not `main`, and use a pull request for
  integration into `main`.

## What this repository contains

This repository contains independent Red Discord bot cogs for The Brain Scoop
community. Each cog is a top-level package that can be installed separately
through Red's Downloader; see the root `README.md` for install commands.
The cogs are plugins for Red-DiscordBot, using its commands and configuration
APIs and discord.py; they are not services that run independently of Red.

- `musicleague/` is the weekly music game. Its Discord commands, views, and
  scheduling live in `musicleague.py`; reusable URL, playlist, schedule, and
  scoring logic is in `logic.py`. The banner is in `assets/`.
- `restrictedaccess/` manages restricted roles, access requests, moderator
  review, and its persisted notice/ban schedule in `restrictedaccess.py`;
  calendar-month arithmetic is in `logic.py`.
- `extendedmodlog/` is a locally maintained fork extending Red's modlog.
  Commands and configuration are in `extendedmodlog.py`, event listeners in
  `eventmixin.py`, and default settings in `settings.py`.
- `guildstats/` is a locally maintained fork producing message, voice, and
  activity statistics images. Start with `guildstats.py` and `view.py`; bundled
  images/fonts are in `data/`, translations in `locales/`, and its command
  guide in `README.rst`.
- `cmdlog/` is a GPL-3.0 fork of Vexed's command-usage logger. Commands and
  event listeners are in `cmdlog.py`, log records in `objects.py`, channel
  delivery in `channellogger.py`, and upstream utilities in `vexutils/`.
- `tests/` contains `unittest` tests for pure cog logic and mocked cog
  interactions; some interaction tests require discord.py.
- Each cog's `info.json` declares its metadata and any extra dependencies;
  root `info.json` describes the repository, not a cog. `pyproject.toml`
  configures formatting and Pyright rather than defining a project build.

The forks retain their upstream attribution and licenses; see `README.md` for
their sources. Preserve those credits and licenses when changing them.

## Updating forked cogs

- For an upstream update, use the matching skill:
  [ExtendedModLog](skills/update-extendedmodlog/SKILL.md),
  [GuildStats](skills/update-guildstats/SKILL.md), or
  [CmdLog](skills/update-cmdlog/SKILL.md). Follow it even when the update is
  requested without naming the skill.
- Treat the recorded upstream revision as a comparison baseline, not a reason
  to replace the local package. Compare the old upstream, the requested target,
  and the current local code, including uncommitted changes. Port upstream
  changes while preserving or adapting local behavior, and review additions,
  deletions, assets, dependencies, licenses, and persisted-data compatibility.
- Do not merge an entire upstream repository into this multi-cog repository,
  overwrite local work, or advance the recorded baseline for a partial update.
  If a customization cannot be reconciled or the baseline cannot be established
  reliably, explain the uncertainty and ask before making a destructive choice.
  Document the resulting revision and local differences; report skipped changes
  and validation that could not be performed.

## Important behavior and compatibility

- Music League rounds start Sunday in the configured time zone (UTC by
  default): submissions run Sunday through Tuesday, voting Wednesday through
  Saturday. Ballots allow at most seven points, one to three per song, and no
  self-votes. Round state is stored per guild in Red's `Config`. A round with no
  submissions has no voting: `_publish_playlist` posts a notice (no role ping)
  with the next submission opening time instead of a playlist.
- When the previous round has winners, the submissions announcement is preceded
  by a results message (pings winners only) with a persistent "Choose the theme"
  button (`mlprompt:<completed week>`). The button and `/musicleague prompt` share
  `_set_winner_prompt`; the first winner's theme disables the button. The
  submissions message no longer mentions winners.
- Resolver: YouTube→Spotify uses ListenBrainz labs `spotify-id-from-metadata`
  (`release_name` must be sent, even empty), then MusicBrainz and SpotAPI search;
  candidates are re-verified through
  the Spotify embed. SpotAPI 2.1 requires Python 3.11+ and its catalogue
  session must be closed on unload. Official (OMV) videos may run up to 90s
  longer than the matched audio release. Bump `CACHE_VERSION` when matching
  changes so cached partial results are retried.
- Music League registers dynamic submission and voting items at cog load when
  supported and runs a 15-minute scheduler. Interactive playlists require
  discord.py 2.6.0+ Components V2 and dynamic item APIs; unavailable support
  is logged and playlists do not fall back to non-interactive embeds. Other
  branded messages can fall back to embeds. See `README.md` for keyless
  cross-platform resolution, search-fallback, duplicate-policy, and cache behavior.
- Restricted Access persists notice and ban deadlines in guild configuration,
  restores pending review views on load, and checks its schedule every ten
  minutes. Calendar-month arithmetic clamps invalid month-end dates; failed
  cleanup is retried rather than treated as complete. Its complete workflow
  needs the permissions and privileged intent listed in `README.md`.
- The Black target (`py38`) and CI's Python 3.8 syntax lint are not a
  repository-wide runtime compatibility guarantee: for example, GuildStats
  declares Python 3.10+ and Red 3.5.3+ in its metadata. Check the relevant
  cog's `info.json` and Red/discord.py APIs before changing compatibility.
- Music League requires Python 3.11+ and lists `pytz`, `aiohttp`, `ytmusicapi`,
  and `spotapi>=2.1.3,<2.2`; GuildStats lists Pillow, Plotly,
  pandas, `kaleido==0.1.0`, and fonttools. Red supplies the framework context;
  check each cog's metadata rather than assuming a shared dependency set.

## Adding or changing a cog

- Keep each cog independently installable and avoid coupling one cog to another.
- A new cog package should include `__init__.py` with an async `setup(bot)`
  function, its implementation module(s), and a package-level `info.json`.
- Keep reusable, framework-independent logic in a small module that can be
  tested without a running Discord bot.
- Update the root `README.md` install instructions and cog table for new cogs.
  Update the root `info.json` only for repository-wide metadata.
- For forks, retain upstream credits and licenses and document local changes.
- Whenever adding a forked cog, create a matching `.github/skills/<name>/SKILL.md`
  with upstream source, revision tracking, local adaptations, update procedure,
  and relevant validation. Link it from the fork-update section above and add
  the upstream revision to the root `README.md`. Maintain both when updating
  the fork; do not record a complete baseline for a partial integration.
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
  `python -m unittest tests.test_restrictedaccess_logic`. If the `tests` module
  cannot be resolved, use discovery, for example
  `python -m unittest discover -s tests -p test_musicleague_logic.py`.
- Run all unit tests with `python -m unittest discover -s tests`.
- The tests do not require a running Discord bot; mocked interaction tests
  require discord.py and may be skipped when it is unavailable. They do not
  validate real Discord permissions, scheduler execution, or live integrations.
  Exercise those changes in a suitable Red test server where possible.
- CI's lint workflow runs
  `python -m flake8 . --count --select=E9,F7,F82 --show-source` on Python 3.8;
  CodeQL analyzes Python and GitHub Actions. These checks are not a substitute
  for the unit tests or an integration check.
- Check patches with `git diff --check`. Validate package and repository JSON
  metadata after editing it.
- If Python or imports are unavailable, check the selected interpreter and
  relevant cog dependencies before retrying; report any validation that could
  not run. For live failures, check Red's cog logs, configured channels,
  permissions, and required intent/API support before changing scheduling or
  interaction logic. Music League logs under `red.brainscoop-cogs.musicleague`
  and Restricted Access under `red.brainscoop-cogs.restrictedaccess`.
- Do not add dependencies unless the feature needs them. Preserve existing
  behavior outside the requested change and update directly related docs.
