.. _guildstats:
==========
GuildStats
==========

This is the cog guide for the ``GuildStats`` cog. This guide contains the collection of commands which you can use in the cog.
Through this guide, ``[p]`` will always represent your prefix. Replace ``[p]`` with your own prefix when you use these commands in Discord.

.. note::

    Ensure that you are up to date by running ``[p]cog update guildstats``.
    If there is something missing or something that needs improving in this local copy, create an issue `here <https://github.com/danishduckling/Brainscoop-Cogs/issues>`_.
    This documentation is generated everytime this cog receives an update.

---------------
About this cog:
---------------

A cog to generate images with messages and voice stats, for members, roles, guilds, categories, text channels, voice channels and activities!
Stats cards use a restrained slate dashboard theme with blue and teal data
accents, smoothed charts, and clearly labeled controls for switching between
stats and chart views, refreshing the image, and closing it. The main guild
view includes a 30-day community pulse with active-member, participation, and
messages-per-active-member metrics. Bundled SVG icons are rasterized at high
resolution for crisp headers, statistics, and controls.

---------
Commands:
---------

Here are all the commands included in this cog (27):

* ``[p]guildstats ["humans"|"bots"|"both"=humans] [show_graphic=False] <_object>``
 Generate images with messages and voice stats, for members, roles, guilds, categories, text channels, voice channels and activities.

* ``[p]guildstats activities ["humans"|"bots"|"both"=humans]``
 Display stats for activities in this guild.

* ``[p]guildstats activity ["humans"|"bots"|"both"=humans] <activity_name>``
 Display stats for a specific activity in this guild.

* ``[p]guildstats category ["humans"|"bots"|"both"=humans] [show_graphic=False] [category]``
 Display stats for a specified category.

* ``[p]guildstats channel ["humans"|"bots"|"both"=humans] [show_graphic=False] [channel=<this channel>]``
 Display stats for a specified channel.

* ``[p]guildstats disable``
 Disable the cog in this guild/server.

* ``[p]guildstats enable``
 Enable the cog in this guild/server.

* ``[p]guildstats getdebugloopsstatus``
 Get an embed for check loop status.

* ``[p]guildstats graphic ["humans"|"bots"|"both"=humans] [_object]``
 Display graphic for members, roles guilds, text channels, voice channels and activities.

* ``[p]guildstats guild ["humans"|"bots"|"both"=humans] [show_graphic=False]``
 Display stats for this guild.

* ``[p]guildstats ignoreactivity <activity_name>``
 Ignore or unignore a specific activity.

* ``[p]guildstats ignorecategory <category>``
 Ignore or unignore a specific category.

* ``[p]guildstats ignorechannel <channel>``
 Ignore or unignore a specific channel.

* ``[p]guildstats ignoreme``
 Asking GuildStats to ignore your actions.

* ``[p]guildstats ignoreuser <user>``
 Ignore or unignore a specific user.

* ``[p]guildstats member [show_graphic=False] [member=<you>]``
 Display stats for a specified member.

* ``[p]guildstats memberactivities [member=<you>]``
 Display stats for the activities of a specified member.

* ``[p]guildstats messages ["humans"|"bots"|"both"=humans] [show_graphic=False]``
 Display stats for the messages in this guild.

* ``[p]guildstats monthly ["humans"|"bots"|"both"=humans] ["messages"|"voice"=messages] ["members"|"channels"=members]``
 Display monthly stats leaderboard for voice/messages members/channels.

* ``[p]guildstats purge <"all"|"messages"|"voice"|"activities">``
 Purge Config for the current guild.

* ``[p]guildstats purgeoldmembers``
 Purge old members data.

* ``[p]guildstats role [show_graphic=False] [role]``
 Display stats for a specified role.

* ``[p]guildstats setdefaultstate <state>``
 Enable or disable by default the cog in the bot guilds.

* ``[p]guildstats toggleactivitiesstats <state>``
 Enable or disable activities stats.

* ``[p]guildstats top ["humans"|"bots"|"both"=humans] ["messages"|"voice"=messages] ["members"|"channels"=members]``
 Display top stats leaderboard for voice/messages members/channels.

* ``[p]guildstats voice ["humans"|"bots"|"both"=humans] [show_graphic=False]``
 Display stats for the voice in this guild.

* ``[p]guildstats weekly ["humans"|"bots"|"both"=humans] ["messages"|"voice"=messages] ["members"|"channels"=members]``
 Display weekly stats leaderboard for voice/messages members/channels.

------------
Installation
------------

Add this repository to Red's Downloader if it has not already been added:

.. code-block:: ini

    [p]repo add brainscoop-cogs https://github.com/danishduckling/Brainscoop-Cogs

Install and load the locally maintained cog:

.. code-block:: ini

    [p]cog install brainscoop-cogs guildstats
    [p]load guildstats

This copy removes the runtime dependency on the separate ``AAA3A_utils`` cog
repository. Red installs Plotly, Kaleido, Pillow, pandas, and fonttools from this
cog's metadata during installation. SVG icons are rasterized by the bundled
Pillow-based renderer, so they require no CairoSVG or native Cairo library.
Administrators should not need to run ``pipinstall`` unless Downloader was
blocked from installing a dependency. Missing chart dependencies produce an
actionable message when used.

GuildStats requires Plotly 6.1 or newer and Kaleido 1 or newer for chart export.
If either package is missing, the bot owner can install the current exporter
with ``[p]pipinstall "kaleido>=1"``. Kaleido 1 requires Chrome or Chromium on
the bot host; after installing the packages or browser, run
``[p]reload guildstats``. Charts automatically fall back to the bundled
Pillow-based renderer when the external image exporter or browser is unavailable,
including charts opened from member, role, channel, and guild stats cards.

--------
Credits:
--------

GuildStats was created by `AAA3A <https://github.com/AAA3A-AAA3A>`_ and is
adapted here from
`AAA3A-cogs/guildstats <https://github.com/AAA3A-AAA3A/AAA3A-cogs/tree/01b7c6f3f8a46516decb0ccaeb3f8c36f5ac70da/guildstats>`_
at commit ``01b7c6f3f8a46516decb0ccaeb3f8c36f5ac70da``.
The original MIT license is included in ``LICENSE.txt``. The bundled Noto Sans
font is licensed separately under the SIL Open Font License 1.1; see
``data/OFL.txt``.

Thanks to Kreusada for the Python code to automatically generate the original
cog documentation.