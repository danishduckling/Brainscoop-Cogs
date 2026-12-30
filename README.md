# Brain Scoop Cogs

Red cogs developed for, or adapted for use by, The Brain Scoop Discord community.
Each cog is maintained as its own package so cogs can be installed and updated
independently.

## Install

Make sure Red's Downloader cog is available, then add this repository:

```text
[p]repo add brainscoop-cogs https://github.com/danishduckling/Brainscoop-Cogs
[p]cog install brainscoop-cogs musicleague
[p]load musicleague
```

To install the modular Utility Commands cog:

```text
[p]cog install brainscoop-cogs utilitycommands
[p]load utilitycommands
```

Its `/say` command (also available as `[p]say`) lets moderators send a
bot-authored message in the current or selected channel. Prefix commands retain
all attachments from the invoking message, while slash commands support one
attachment option. Mentions in sent text are not allowed to ping. The command
requires Manage Messages permission through Red's moderator checks.

Bot owners can set a persistent bot presence with `/botstatus playing`,
`/botstatus listening`, `/botstatus watching`, and `/botstatus competing`.
Each accepts a presence and activity text. The prefix syntax is
`[p]botstatus <activity> <status> <text>`, as in `[p]botstatus playing online
The Brain Scoop`. Use `[p]botstatus streaming <url> <text>` or
`/botstatus streaming` with an http(s) stream URL. `/botstatus clear` removes
the saved presence. The setting is restored when Red starts and reconnects.

To install Restricted Access:

```text
[p]cog install brainscoop-cogs restrictedaccess
[p]load restrictedaccess
```

To install ExtendedModLog instead:

```text
[p]cog install brainscoop-cogs extendedmodlog
[p]load extendedmodlog
```

To install GuildStats, locally adapted from AAA3A's MIT-licensed cog:

```text
[p]cog install brainscoop-cogs guildstats
[p]load guildstats
```

To install CmdLog, adapted from Vexed's GPL-3.0-licensed cog:

```text
[p]cog install brainscoop-cogs cmdlog
[p]load cmdlog
```

The repository does not need to be listed in Red's public index to be added by
its Git URL.

CmdLog starts tracking command use when loaded, including commands in DMs, and
writes records to Red's logs as well as a bounded in-memory cache. The cache is
cleared on unload; bot logs remain until rotated. The owner can search the cache
with `[p]cmdlog` and optionally configure a channel. Full prefix-command
content, including arguments, is off by default; enabling
`[p]cmdlog content true` can record sensitive information. Channel logs may
persist until deleted. The upstream cog does not support individual
data-deletion requests for these logs. It also checks upstream versions through
external services on load.

ExtendedModLog can log bans independently of member departures. Enable it with
`[p]modlog toggle true member_ban`; it uses the standard modlog channel unless
you set another with `[p]modlog channel #channel member_ban`. Ban embeds are black
by default and can be customized with `[p]modlog colour <colour> member_ban`.
They include the moderator and reason when a matching audit-log entry is
available. The bot needs the View Audit Log permission for those details and
the ban event requires the Discord moderation/bans intent. Without Embed Links
permission or with embeds disabled for the event, a text message is sent.

The interactive Music League playlist uses Discord Components V2 through
discord.py's `LayoutView` API, which was added in discord.py 2.6.0. Red installs
may bundle a different discord.py version; Music League logs an explicit error
and does not fall back to a non-interactive embed playlist if the required
component API is unavailable. Announcements and command responses use gold-accented
Components V2 layouts when supported, with standard embeds as a compatibility
fallback. Every public Music League message includes the supplied banner;
ephemeral command responses and private prompts omit it. The submissions
announcement gives the weekly theme a prominent
headline, breaks the instructions into short sections, and shows a live
submission deadline. Players who have already submitted can use the submission
button to privately view their entry and change it. Playlist entries retain their
artwork thumbnails where available. Longer player-facing messages use clear section headings to make the
next step easy to spot. Playlist service links use the server's custom
`Spotify` and `Youtube` emoji when available; the link labels remain readable
without them. Playlist entries can use **Listen on Discord** to open a private
Spotify or YouTube player without posting a link to the channel.
`/musicleague preview` reuses the live playlist and submission renderers for
accurate samples. Public samples include the banner; private samples do not.

Music League graphics by `@ThatMadisyn` on Discord.

Music League accepts individual Spotify tracks and YouTube or YouTube Music
videos only. Spotify short links must resolve to a Spotify track; if they
cannot be verified, submit the direct track link instead. Existing saved entries
are not removed. Track resolution is keyless: Spotify embed metadata identifies
Spotify tracks, `ytmusicapi` identifies YouTube Music songs and audio tracks,
MusicBrainz or ListenBrainz may provide a direct Spotify track for a YouTube
submission (verified against Spotify metadata before use), and
Deezer enriches a verified match with an ISRC. The resolver never requires an
account or API key. A playlist shows the submitted track and any verified
direct counterpart; if no counterpart can be verified, only the submitted
service's link is shown. Resolution failure never blocks the submission.
Direct identities are cached persistently; partial matches are retried after
24 hours and unresolved metadata after one hour.

For an optional additional YouTube-to-Spotify search fallback, install
`spotapi>=2.1.3,<2.2` into Red's Python environment and reload Music League:

```text
python -m pip install "spotapi>=2.1.3,<2.2"
[p]unload musicleague
[p]load musicleague
```

SpotAPI 2.1 requires Python 3.11 or newer, uses unofficial Spotify web-player
interfaces, and is GPL-3.0 licensed. It is not required by the cog. Its
search results must pass the existing matching rules and Spotify embed
verification; if it is unavailable or fails, the existing providers and
source-only submission behavior remain available. Cached partial matches can
take up to 24 hours to retry; an admin or Game Master can run
`/musicleague forceresolve member:<member>` for a current submission.

Exact duplicate identities (Spotify ID, YouTube Music video ID, or ISRC) are
always blocked. Admins can scope duplicate checks to the `round` or `league`
with `/musicleague duplicatescope` and choose `block`, `warn`, or `off` for
different versions with `/musicleague sameworkpolicy`; the defaults are
`league` and `block`. Version-aware matching recognizes live, acoustic, remix,
demo, instrumental, karaoke, cover, sped/slowed, reverb, session, unplugged,
extended, and venue-specific live variants. Remasters and radio edits retain
the same base-song identity without enabling duplicates by a different primary
artist. Admins can inspect or repair entries with `/musicleague identity`,
`/musicleague forceresolve`, `/musicleague manuallinks`, and
`/musicleague forceaccept`. Players can add a verified missing Spotify link
with `/musicleague upgradelink spotify_url:<url>`.
Admins can run `/musicleague testlink url:<url>` to diagnose an arbitrary link.
The private result separates source-metadata confidence from cross-platform
match confidence and includes the resolver path, parser output, per-candidate
match scores, and a full JSON data dump without changing cache or game data.
Admins can assign a Game Master role with `/musicleague gamemaster role:<role>`.
Members of that role may also run `/musicleague forceresolve`,
`/musicleague forceprompt`, `/musicleague triggerphase`, and
`/musicleague testlink`; it grants no
other Music League permissions. Omit `role` to clear the setting.

For testing, a bot admin or server administrator can run
`/musicleague restart confirm:True` to permanently clear this server's game
history, including submissions, votes, themes, results, and cached track
identities. The private warning includes a confirmation button. The announcement
channel, notification role, Game Master role,
time zone, and duplicate policies are retained. The restart opens submissions immediately
and posts the new phase without a role ping when possible. If the scheduled
phase is voting, submissions remain open for the rest of that week unless an
admin runs `/musicleague triggerphase voting`. Existing Discord messages are
not deleted, but old playlist vote buttons expire. Omit confirmation to see
the warning without clearing data.

### Music League command reference

Unless noted otherwise, **Admin** means a Red bot admin or a server member
with Manage Server. **Game Master** means a member of the role configured with
`/musicleague gamemaster`.

| Command | Who can use it | Purpose |
| --- | --- | --- |
| `/musicleague` | Everyone | Show the current week, phase, theme status, and schedule time zone. |
| `/musicleague preview` | Admin | Post a public gallery demonstrating the messages and controls the cog can generate. |
| `/musicleague testlink url:<url>` | Admin or Game Master | Resolve and diagnose a song link without changing cache or round data. |
| `/musicleague timezone timezone_name:<IANA zone>` | Admin | Set the time zone used for Sunday/Wednesday phase changes. |
| `/musicleague duplicatescope scope:<round\|league>` | Admin | Choose whether duplicate detection checks only this round or all league history. |
| `/musicleague sameworkpolicy policy:<block\|warn\|off>` | Admin | Choose how to handle live, acoustic, remix, or other same-work versions. |
| `/musicleague identity member:<member>` | Admin | Inspect the stored resolver identity for the member's current submission. |
| `/musicleague forceresolve member:<member>` | Admin or Game Master | Ignore the cached identity and resolve the member's current submission again. |
| `/musicleague manuallinks member:<member> [spotify_url] [youtube_music_url]` | Admin | Set verified direct service links for a resolved submission. |
| `/musicleague forceaccept member:<member> url:<url>` | Admin | Submit or replace a member's song while bypassing duplicate blocking. |
| `/musicleague channel channel:<channel>` | Admin | Set the public channel for phase, results, and playlist announcements. |
| `/musicleague notifyrole role role:<role>` | Admin | Set the role mentioned when submissions or voting open. |
| `/musicleague notifyrole remove` | Admin | Clear the announcement notification role. |
| `/musicleague gamemaster [role:<role>]` | Admin | Set the Game Master role; omit `role` to clear it. |
| `/musicleague forceprompt prompt:<text>` | Admin or Game Master | Set or replace the current round's theme and refresh an active submissions announcement. |
| `/musicleague restart confirm:<True\|False>` | Bot admin or Administrator | Clear game history and reopen submissions; settings are retained. |
| `/musicleague triggerphase phase:<submissions\|voting>` | Admin or Game Master | Force the current round into a phase and publish its announcement. |
| `/musicleague submit url:<url>` | Everyone during submissions | Submit a song or replace the caller's current submission. |
| `/musicleague upgradelink spotify_url:<url>` | Current submitter | Add a verified Spotify direct link to the caller's current submission. |
| `/musicleague playlist` | Everyone during voting | Show the public playlist privately through a slash response. Prefix use remains public. |
| `/musicleague scoreboard` | Everyone | Show the previous completed round's scores and winners. |
| `/musicleague prompt prompt:<text>` | Current round winner(s) | Set the prompt for the round after next; the first tied winner to choose wins the choice. |
| `/musicleague vote song_number:<number> points:<1\|2\|3>` | Players | Privately allocate points to a non-self submission within the seven-point ballot. |
| `/musicleague unvote song_number:<number>` | Players | Remove the caller's points from one song. |
| `/musicleague myvotes` | Players | Privately show the caller's ballot and remaining points. |

## Cogs

Restricted Access review cards have an **Ask a follow-up** button. Moderators
can send a question in a private thread without deciding the request; it stays
pending until approved or denied. Denial requires a reason, which is posted in
the same thread if one exists, or in a new private thread otherwise. Moderator
messages are quoted separately from the bot's instructions. Threads
are under the restricted channel and invite the requester and reviewing moderator;
authorized moderators can open **Moderator actions** for a private menu to
resolve and close or restore access and close. After denial, they can also kick
and close. Kicking requires
Kick Members permission, appropriate Discord role hierarchy, and confirmation.
Closing a conversation locks and archives the thread.
Only invited members and people with Manage Threads can view the thread, and
they must also be able to view its parent channel. Both participants need
View Channel, Read Message History and Send Messages in Threads there. The bot
needs View Channel, Read Message History, Create Private Threads,
Send Messages in Threads and Manage Threads there, in addition to the
permissions listed below. Restriction and ban schedules do not
change when a request is denied or a conversation is closed. Review-thread
conversations are Discord messages subject to the server's retention policy.
If access is restored, the member may lose access to the thread along with the
restricted channel. On cog reload, existing pending review cards are updated
with the follow-up button when the bot can access their review channel.
If a pending review card was deleted, an authorized moderator can use
`/restricted clearrequests member:<member>` to clear that member's pending
requests so they can request another review. Completed decisions remain in the
history, and any existing review thread can still be resolved and closed.
If a review cannot find the restricted channel, `[p]restricted` shows the
configured channel ID even when it is absent from the bot's cache; review
threads also try to fetch the configured channel from Discord.
If no restricted channel is configured, review errors offer a channel selector;
configuring it still requires the same permissions as `/restricted channel`.
Setting `/restricted channel` succeeds only after the instructions are pinned;
the appearance of a posted message alone does not confirm the setting was saved.
If pinning fails, check the bot's Pin Messages permission and the channel's
pinned-message limit, then run the command again. The previous setting is retained.

Use `/restricted exemptrole role:<role>` to toggle a role's exemption from
scheduled bans; omit the role to list exemptions. Each use displays the current
list. Members with any exempt role are skipped, even if they also have the
restricted role. Exemptions apply to scheduled bans only.

The scheduled warning is posted in the restricted channel alongside the pinned
review panel. After a successful ban run, the bot removes the warning and
schedules the next notice three calendar months later. If warning removal fails,
it is retried without repeating the completed bans. Warnings posted before
this update were not tracked and must be removed manually. A pending review
does not pause or cancel any ban deadline already announced by a warning.

### Utility Commands (`utilitycommands`)

**Status:** Implemented

- Provides `/say` and `[p]say` for bot-authored text and attachments.
- Lets bot owners manage a persistent playing, listening, watching, competing,
  or streaming presence through `/botstatus`.
- Splits commands into focused mixins so more features can be added
  independently.

### Restricted Access (`restrictedaccess`)

**Status:** Implemented

- Configure channels and roles with `/restricted channel`, `/restricted role`,
  `/restricted reviewchannel`, and `/restricted staffrole`.
- `/restricted restrict` and `/restricted unrestrict` add or remove only the
  configured restricted role.
- A pinned panel collects private access requests. Moderators approve or deny
  them in the configured review channel.
- A persisted schedule posts a one-week warning every three calendar months and
  bans members who still have the restricted role, unless they have an exempt
  role.
- The complete workflow requires Manage Roles, Pin Messages, Ban Members, and
  Discord's privileged Server Members intent.

### Music League (`musicleague`)

**Status:** Implemented

- Manages weekly playlists with submission, voting, score, playlist, and prompt
  commands.
- Resolves submission metadata and cross-platform identities through keyless
  providers, then persists verified identities for duplicate detection.
- Shows direct Spotify and YouTube links while omitting unverified counterpart
  links.
- Uses a private submission form and point-based playlist voting. Players
  cannot vote for themselves or submit a track that has already been used.
- Uses gold-accented Discord Components V2 layouts when available, with standard
  embeds as a compatibility fallback.
- Includes the Music League banner in public static messages and playlist
  pages, but not in private ephemeral responses.
- Sends successful submitters a private preview of their playlist entry, with
  artwork aligned with the song entry, available service links, and a prefilled
  **Change submission** button.
- Lets playlist viewers listen privately in Discord through a Spotify or
  YouTube URL unfurl.
- Lets admins preview public and private message designs with
  `/musicleague preview`.
- Announces the previous round's results before the next round opens. Only
  winners can use the **Choose the theme** button, and the first tied winner to
  submit a prompt chooses the next theme.
- Lets admins configure the schedule time zone, announcement channel,
  duplicate rules, and notification role. They can also inspect, force-resolve,
  manually repair, or override submissions.
- Publishes voting playlists automatically at the start of voting. If no songs
  were submitted, voting is skipped and the next submission opening time is
  announced. The default schedule uses UTC.

### ExtendedModLog (`extendedmodlog`)

**Status:** Fork

Based on
[TrustyJAID/Trusty-cogs at `596f3c9c3c3e5766c9e9bc43fb230a4334d2d29b`](https://github.com/TrustyJAID/Trusty-cogs/tree/596f3c9c3c3e5766c9e9bc43fb230a4334d2d29b/extendedmodlog),
with locally configurable ban logging and a retained license file.

### GuildStats (`guildstats`)

**Status:** Fork

Locally maintained from
[AAA3A's GuildStats at `01b7c6f3f8a46516decb0ccaeb3f8c36f5ac70da`](https://github.com/AAA3A-AAA3A/AAA3A-cogs/tree/01b7c6f3f8a46516decb0ccaeb3f8c36f5ac70da/guildstats),
retaining the original MIT license and author credit.

- Uses a restrained slate dashboard theme and supersampled SVG icons.
- Includes smoothed activity charts and 30-day community-pulse metrics.
- Provides labeled refresh, chart, and close controls.
- Does not require the separate `AAA3A_utils` cog repository.

### CmdLog (`cmdlog`)

**Status:** Fork

Unmodified package from
[Vexed01/Vex-Cogs at `87e0a81b15b8103fc59e29153b8970f5bb1579cb`](https://github.com/Vexed01/Vex-Cogs/tree/87e0a81b15b8103fc59e29153b8970f5bb1579cb/cmdlog).
CmdLog and its bundled utilities retain their GPL-3.0 license in
`cmdlog/LICENSE.txt`.

Installing a cog does not mean it is feature-complete. Check its cog information
and release notes before enabling it on a production bot.

## Adding a cog

Create a top-level package directory for each cog. Include an `__init__.py`
with an async `setup(bot)` entry point, the cog's Python module(s), and a
package-level `info.json`. Keep dependencies and files needed by that cog
inside its package where practical, so it remains independently installable.

Update the root `info.json` only for repository-wide information. For a fork,
retain its upstream attribution and license, and describe the upstream source
and local changes in this README and the cog's metadata. Record the full
upstream commit used for the package and update it after each complete upstream
integration; do not advance it for a partial update.
