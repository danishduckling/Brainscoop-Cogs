---
name: update-cmdlog
description: Update the local CmdLog fork from Vexed01's upstream while preserving licensing, behavior, and its recorded revision.
---

# Update CmdLog from upstream

Follow the fork-update rules in `.github/copilot-instructions.md`. Use this skill
when asked to check, compare, or integrate upstream changes for CmdLog. A
request to check for updates alone does not authorize applying them.

## Source and baseline

- Upstream: `https://github.com/Vexed01/Vex-Cogs`, package `cmdlog/`.
  Discover the current default branch; honor any explicitly requested revision.
- The full upstream snapshot SHA is recorded in the root `README.md`. This is
  the repository commit used to obtain the package, not necessarily the most
  recent commit that changed the package.
- The initial import copies the upstream package unchanged and retains the
  upstream GPL-3.0 license in `cmdlog/LICENSE.txt`. Preserve the license and
  Vexed's attribution, and review any subsequent local changes.

## Behavior and integration

- `cmdlog/vexutils/` is bundled upstream and synced there from
  `Vexed01/vex-cog-utils`; compare and update it as part of the CmdLog package,
  including its `commit.json`, rather than treating it as a separate installed
  cog or assuming its newest independent revision is compatible.
- Command use is logged to Red's logs and a bounded in-memory cache; optional
  channel logging and full prefix-command content change where sensitive data
  may be retained. Preserve the end-user data statement, owner-only access,
  configuration identity, cache and logging behavior unless a change is
  explicitly requested. Review data-handling and permission changes carefully.
- Upstream's setup performs version checks against external services; account
  for that behavior and its failure handling when testing or updating.

## Procedure

1. Follow the repository branching rule in `.github/copilot-instructions.md`:
   if on `main`, create an `update/cmdlog-...` branch before editing. Check
   `git status --short` and preserve existing work. In a separate
   temporary upstream checkout, resolve the requested target to an immutable
   commit. Compare old upstream to target and old upstream to the local
   package, including added or removed files, bundled utilities, and any newer
   local changes.
2. Port relevant upstream changes into only this package, reconciling local
   adaptations. Review license and attribution, dependencies, supported Red
   and Python versions, data handling, commands, permissions, and lifecycle.
   Do not copy upstream repository-wide files blindly.
3. Run relevant focused tests, the repository syntax lint, JSON validation for
   edited metadata, and `git diff --check`. In a suitable Red test server,
   verify loading, command logging, owner-only access, cache and optional
   channel behavior. Report any live checks that could not be performed.
4. After a complete integration, update the upstream snapshot link and full
   SHA in `README.md` and document local differences. For a partial update,
   keep the previous baseline and record what was included or omitted.
   Summarize revisions, preserved adaptations, conflicts, and validation.
