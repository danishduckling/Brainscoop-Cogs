async def setup(bot):
    from .utilitycommands import UtilityCommands

    await bot.add_cog(UtilityCommands(bot))
