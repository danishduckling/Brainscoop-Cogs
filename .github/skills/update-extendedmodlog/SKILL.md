---
name: update-extendedmodlog
description: Update the ExtendedModLog fork from TrustyJAID's upstream and maintain its recorded revision.
---

# Update ExtendedModLog from upstream

Follow the fork-update rules in `.github/copilot-instructions.md`. Use this skill
when asked to check, compare, or integrate upstream changes for ExtendedModLog.
A request to check for updates alone does not authorize applying them.

## Source and baseline

- Upstream: `https://github.com/TrustyJAID/Trusty-cogs`, package
  `extendedmodlog/`. Discover its current default branch rather than assuming
  it remains `master`; honor an explicitly requested branch or revision.
- The full upstream snapshot SHA is recorded in the root `README.md`; use that
  as the baseline. This is the repository commit used to obtain the package,
  not necessarily the most recent commit that changed the package.

## Local differences and compatibility

- Local `member_ban` logging uses a separate event setting, a red-by-default
  embed, recent matching audit-log attribution when available, and text
  fallback. Its ban cache suppresses a duplicate leave event and is cleared
  on rejoin or when the matching departure is suppressed. Preserve or adapt
  this behavior when
  upstream changes event handlers, event settings, or audit-log lookup.
  Earlier experimental ban-logging changes were intentionally removed; do not
  restore them. Keep the local license and upstream author credits.
- Upstream metadata sets `max_bot_version` to `0.0.0` and `min_bot_version`
  to `3.5.0`. Current Red Downloader ignores a maximum below the minimum;
  check the relevant Red version's compatibility behavior when updating.

## Procedure

1. Follow the repository branching rule in `.github/copilot-instructions.md`:
   if on `main`, create an `update/extendedmodlog-...` branch before editing.
   Check `git status --short` and preserve existing work. In a separate
   temporary upstream checkout, resolve the requested target to an immutable
   commit. Compare the recorded baseline with the target and current local
   package, including files added or removed and newer local changes.
2. Compare old upstream to target and old upstream to local. Port the relevant
   upstream changes into only this package, retaining the local license and
   reconciling any newer local changes. Review settings, event listeners,
   permissions, audit logs, Red/discord.py compatibility, metadata,
   translations and license changes. Do not copy upstream repository-wide
   files blindly.
3. Add focused tests for changed behavior where practical. Run the relevant
   tests, `python -m unittest discover -s tests`,
   `python -m flake8 . --count --select=E9,F7,F82 --show-source`, JSON
   validation for edited metadata, and `git diff --check` as applicable.
   In a suitable Red test server, check voluntary leave, kick and ban logging,
   including missing audit-log permission or actor, and verify configuration
   survives reload. State explicitly if live integration was not tested.
4. After a complete integration, update the upstream snapshot link and full
   SHA in `README.md` and explain any intentional deviations; update upstream
   attribution and compatibility documentation as appropriate. For a partial
   update, retain the previous baseline and record precisely what was included
   or omitted so a later update does not skip changes. Summarize the old and
   new revisions, preserved adaptations, conflicts, and validation.
