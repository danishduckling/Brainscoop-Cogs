async def setup(bot):
    from .MusicLeague import MusicLeague

    await bot.add_cog(MusicLeague(bot))
