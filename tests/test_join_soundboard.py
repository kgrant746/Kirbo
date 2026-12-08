import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

import join_soundboard


class JoinSoundboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = SimpleNamespace(GUILD_ID=42, JOIN_SOUNDBOARD_USER_ID=123, JOIN_SOUNDBOARD_SOUND_ID=456)
        self.channel = Mock(spec=discord.VoiceChannel)
        self.channel.permissions_for.return_value = discord.Permissions(
            view_channel=True, connect=True, speak=True, use_soundboard=True)
        self.channel.send_sound = AsyncMock()
        self.sound = SimpleNamespace(id=456, available=True)
        self.guild = SimpleNamespace(
            id=42, afk_channel=None, get_soundboard_sound=Mock(return_value=self.sound),
            fetch_soundboard_sound=AsyncMock(return_value=self.sound),
            voice_client=SimpleNamespace(channel=self.channel, is_connected=lambda: True),
            me=SimpleNamespace(voice=SimpleNamespace(deaf=False, self_deaf=False, mute=False, suppress=False)),
        )
        self.member = SimpleNamespace(id=123, bot=False, guild=self.guild,
                                      voice=SimpleNamespace(channel=self.channel))

        async def connect(member, *, follow=False):
            self.guild.voice_client = SimpleNamespace(channel=member.voice.channel, is_connected=lambda: True)

        self.music = SimpleNamespace(connect=AsyncMock(side_effect=connect), connect_lock=asyncio.Lock(), changed=Mock())
        self.bot = SimpleNamespace(add_listener=Mock())
        self.listener = join_soundboard.setup(self.bot, self.music, self.config)
        self.before = SimpleNamespace(channel=None)
        self.after = SimpleNamespace(channel=self.channel)

    async def test_join_while_kirbo_is_connected_uses_discord_soundboard(self):
        self.bot.add_listener.assert_called_once_with(self.listener, 'on_voice_state_update')
        await self.listener(self.member, self.before, self.after)
        self.music.connect.assert_awaited_once_with(self.member, follow=True)
        self.channel.send_sound.assert_awaited_once_with(self.sound)
        self.music.changed.assert_called_once()

    async def test_target_join_or_move_does_not_summon_disconnected_kirbo(self):
        self.guild.voice_client = None
        for before in (None, Mock(spec=discord.VoiceChannel)):
            await self.listener(self.member, SimpleNamespace(channel=before), self.after)
        self.music.connect.assert_not_awaited()
        self.channel.send_sound.assert_not_awaited()
        self.guild.get_soundboard_sound.assert_not_called()

    async def test_mute_changes_leaves_and_other_members_do_not_trigger(self):
        for before, after in ((self.channel, self.channel), (self.channel, None)):
            await self.listener(self.member, SimpleNamespace(channel=before), SimpleNamespace(channel=after))
        self.member.id = 999
        await self.listener(self.member, self.before, self.after)
        self.member.id = 123
        self.member.guild.id = 999
        await self.listener(self.member, self.before, self.after)
        self.member.guild.id = 42
        self.member.bot = True
        await self.listener(self.member, self.before, self.after)
        self.music.connect.assert_not_awaited()
        self.channel.send_sound.assert_not_awaited()

    async def test_disabled_or_afk_join_does_not_connect(self):
        self.config.JOIN_SOUNDBOARD_USER_ID = 0
        await self.listener(self.member, self.before, self.after)
        self.config.JOIN_SOUNDBOARD_USER_ID = 123
        self.config.JOIN_SOUNDBOARD_SOUND_ID = 0
        await self.listener(self.member, self.before, self.after)
        self.config.JOIN_SOUNDBOARD_SOUND_ID = 456
        self.guild.afk_channel = self.channel
        await self.listener(self.member, self.before, self.after)
        self.music.connect.assert_not_awaited()

    async def test_sound_missing_from_cache_is_fetched_from_the_server(self):
        self.guild.get_soundboard_sound.return_value = None
        await self.listener(self.member, self.before, self.after)
        self.guild.fetch_soundboard_sound.assert_awaited_once_with(456)
        self.channel.send_sound.assert_awaited_once_with(self.sound)

    async def test_departure_during_lookup_or_connect_cancels_the_sound(self):
        self.member.voice = None
        await self.listener(self.member, self.before, self.after)
        self.music.connect.assert_not_awaited()
        self.member.voice = SimpleNamespace(channel=self.channel)

        async def departed(member, *, follow=False):
            member.voice = None

        self.music.connect.side_effect = departed
        await self.listener(self.member, self.before, self.after)
        self.channel.send_sound.assert_not_awaited()

    async def test_channel_switch_follows_and_replays_the_sound(self):
        self.before.channel = Mock(spec=discord.VoiceChannel)
        await self.listener(self.member, self.before, self.after)
        self.music.connect.assert_awaited_once_with(self.member, follow=True)
        self.channel.send_sound.assert_awaited_once_with(self.sound)

    async def test_missing_permission_unavailable_sound_and_deafened_bot_are_reported(self):
        self.sound.available = False
        with self.assertLogs('join_soundboard', level='WARNING'):
            await self.listener(self.member, self.before, self.after)
        self.sound.available = True
        self.channel.permissions_for.return_value.use_soundboard = False
        with self.assertLogs('join_soundboard', level='WARNING'):
            await self.listener(self.member, self.before, self.after)
        self.music.connect.assert_not_awaited()
        self.channel.permissions_for.return_value.use_soundboard = True
        self.guild.me.voice.self_deaf = True
        with self.assertLogs('join_soundboard', level='WARNING'):
            await self.listener(self.member, self.before, self.after)
        self.channel.send_sound.assert_not_awaited()

    async def test_discord_sound_failure_is_reported_without_breaking_the_listener(self):
        self.channel.send_sound.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'Missing permissions')
        with self.assertLogs('join_soundboard', level='WARNING'):
            await self.listener(self.member, self.before, self.after)
        self.music.changed.assert_not_called()
