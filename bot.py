import asyncio
import os
import logging
from importlib.metadata import version
import discord, config, music, task_manager
from discord.ext import commands, tasks
import command_handler
from task_manager import holiday_check, run_holiday_check, nightly_update, set_channel_name
import curseforge_check
from discord_profile import DiscordProfile
import join_soundboard
import voice_commands
import private

# TO UPDATE DEPENDENCIES: pip install -r requirements.txt --upgrade


intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


command_handler.setup_all(bot)
music.setup_music(bot)
voice = voice_commands.setup(bot, bot.music, private.BLACKLISTED_USERS)
join_soundboard.setup(bot, bot.music, config)
profile = DiscordProfile(bot, bot.music)


@bot.event
async def on_ready():
    voice.start()
    profile.start()
    await profile.update_description()
    guild = discord.Object(id=config.GUILD_ID)
    synced = await bot.tree.sync(guild=guild)
    print(f"{bot.user} online - synced {len(synced)} command(s) to guild {guild.id!r}")

    task_manager.bot = bot
    # CoD Countdown Channel Name Updater
    # if not nightly_update.is_running():
    #     await set_channel_name()
    #     nightly_update.start()

    # Holiday Profile Picture Changer
    if not holiday_check.is_running():
        print("Running holiday check...")   # Test
        await run_holiday_check()
        print("Finished running holiday check task")    # Test
        holiday_check.start()

    # await curseforge_check.check_curseforge_scrape(bot, config.FILES_URL, config.CURSEFORGE_CHANNEL_ID)
    curseforge_check.start(bot)


async def main():
    logging.getLogger(__name__).info('Audio libraries: discord.py=%s, davey=%s, voice_activation=%s',
                                    discord.__version__, version('davey'), voice_commands.enabled())
    from web.app import start
    runner = None
    async with bot:
        try:
            if os.getenv('WEB_ENABLED', 'true').lower() == 'true':
                runner = await start(bot.music)
            await bot.start(config.TOKEN)
        finally:
            await voice.close()
            await profile.close()
            if runner:
                await runner.cleanup()
            await bot.music.close()


if __name__ == '__main__':
    discord.utils.setup_logging()
    asyncio.run(main())
