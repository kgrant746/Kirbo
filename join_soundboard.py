"""Follow a specific member between voice channels and play a server sound."""
import asyncio
import logging

import discord

log = logging.getLogger(__name__)


def setup(bot, music, config):
    async def on_voice_state_update(member, before, after):
        user_id = config.JOIN_SOUNDBOARD_USER_ID
        sound_id = config.JOIN_SOUNDBOARD_SOUND_ID
        channel = after.channel
        if (not user_id or not sound_id or not member.guild.voice_client or member.bot or member.id != user_id
                or member.guild.id != config.GUILD_ID or before.channel == channel
                or not isinstance(channel, discord.VoiceChannel) or channel == member.guild.afk_channel):
            return

        try:
            sound = member.guild.get_soundboard_sound(sound_id)
            if sound is None:
                sound = await member.guild.fetch_soundboard_sound(sound_id)
            if not sound.available:
                raise ValueError('The configured server sound is unavailable. Check Server Settings > Soundboard.')
            # A member can leave again while the sound lookup or voice handshake is pending.
            if not member.voice or member.voice.channel != channel:
                return
            permissions = channel.permissions_for(member.guild.me)
            if not (permissions.view_channel and permissions.connect and permissions.speak and permissions.use_soundboard):
                raise ValueError('Kirbo needs View Channel, Connect, Speak, and Use Soundboard permissions in the joined channel.')
            await music.connect(member, follow=True)
            async with music.connect_lock:
                voice = member.guild.voice_client
                if (not voice or not voice.is_connected() or voice.channel != channel
                        or not member.voice or member.voice.channel != channel):
                    return
                bot_voice = member.guild.me.voice
                if not bot_voice or bot_voice.deaf or bot_voice.self_deaf or bot_voice.mute or bot_voice.suppress:
                    raise ValueError('Unmute and undeafen Kirbo before it can use the soundboard.')
                await channel.send_sound(sound)
                music.changed()
        except ValueError as error:
            log.warning('Join sound skipped: %s', error)
        except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError, OSError) as error:
            log.warning('Could not play join sound %s for member %s (%s): %s',
                        sound_id, user_id, type(error).__name__, error)

    bot.add_listener(on_voice_state_update, 'on_voice_state_update')
    return on_voice_state_update
