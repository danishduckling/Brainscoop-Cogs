---
name: update-guildstats
description: Update the local GuildStats fork from AAA3A's upstream while preserving and adapting local customizations.
---

# Update GuildStats from upstream

Follow the fork-update rules in `.github/copilot-instructions.md`. Use this skill
when asked to check, compare, or integrate upstream changes for GuildStats.
A request to check for updates alone does not authorize applying them.

## Source and baseline

- Upstream: `https://github.com/AAA3A-AAA3A/AAA3A-cogs`, package
  `guildstats/`. Discover its current default branch rather than assuming a
  branch name; honor an explicitly requested branch or revision.
- The full upstream snapshot SHA is recorded in the root `README.md` and
  linked in `guildstats/info.json`. This is the repository commit used to
  obtain the package, not necessarily the latest commit affecting the package.
- Local import: `2bc0dc8c7237d1ab147b7736f3d1e35078b27a2d`. Inspect the
  current worktree and subsequent history as well, not just the import.

## Local differences to preserve or consciously adapt

- The package must remain independently installable without `AAA3A_utils`.
  The local `__init__.py` omits its loader, `guildstats.py` replaces its cog
  base, loop, interval formatting and menu with local/Red/discord.py
  equivalents, and `view.py` handles view cleanup and message deletion locally.
  Adapt new upstream uses rather than silently adding that dependency back.
- Local rendering uses bundled `data/NotoSans[wdth,wght].ttf` with Regular
  and Bold variations rather than upstream's Arial files. Preserve font
  licensing (`data/OFL.txt`), required icons, and functional rendering; review
  upstream asset changes and any new font requirements.
- `guildstats.py` uses `# shape:` in place of upstream's non-type `# type:`
  shape comments so the configured Python 3.8 syntax lint can parse them.
- `info.json` identifies this as a locally maintained fork and omits the
  `AAA3A_utils` dependency. Retain the original MIT license and author credit,
  and review other dependency, minimum-version, translation and metadata
  changes rather than copying metadata wholesale.
- Preserve existing Config identifiers and stored statistics, data export and
  deletion hooks, save-loop lifecycle, and view behavior unless an explicit
  migration or requested behavior change requires otherwise.

## Procedure

1. Follow the repository branching rule in `.github/copilot-instructions.md`:
   if on `main`, create an `update/guildstats-...` branch before editing. Check
   `git status --short` and preserve existing work. In a separate
   temporary upstream checkout, resolve the requested target to an immutable
   commit. Compare the recorded baseline with the target and with the current
   local package, including files added or removed and newer local changes.
2. Port the relevant upstream changes into only this package, reconciling the
   adaptations above. Review new utilities and dependencies, scheduler and
   view lifecycle, config schema and migrations, assets, locales, metadata,
   and Red/discord.py compatibility. Do not copy upstream repository-wide files
   blindly or assume upstream changes are compatible with local replacements.
3. Add focused tests for changed behavior where practical. Run the relevant
   tests, `python -m unittest discover -s tests`,
   `python -m flake8 . --count --select=E9,F7,F82 --show-source`, JSON
   validation for edited metadata, and `git diff --check` as applicable.
   In a suitable Red test server, verify install/load without `AAA3A_utils`,
   representative stats image rendering and view interactions, statistics
   persistence across reload, and affected export/deletion behavior. State
   explicitly if live integration was not tested.
4. After a complete integration, update the upstream snapshot links and SHA in
   `README.md` and `guildstats/info.json` together;
   document intentional deviations and other relevant compatibility changes.
   For a partial update, retain the previous baseline and record precisely
   what was included or omitted so a later update does not skip changes.
   Summarize old and new revisions, preserved adaptations, conflicts, and
   validation.
