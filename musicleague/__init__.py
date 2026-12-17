async def setup(bot):
    from .musicleague import MusicLeague

    await bot.add_cog(MusicLeague(bot))
