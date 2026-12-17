async def setup(bot):
    from .restrictedaccess import RestrictedAccess

    await bot.add_cog(RestrictedAccess(bot))
