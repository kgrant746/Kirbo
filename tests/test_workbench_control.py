"""Shared playback, reversible fades, manual ownership, and machine authentication."""

import asyncio
import os
import tempfile
import unittest
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

from music_service import MusicController, PlaybackSource, Store, track
from web.app import Website
from workbench_control import ControlLost, WorkbenchControl

KEY = "test-only-control-key-" + "a" * 32


class Voice:
    channel = SimpleNamespace(id=4, name="Music")

    def __init__(self):
        self.playing, self.paused = True, False
        self.commands = []

    def is_connected(self):
        return True

    def is_playing(self):
        return self.playing

    def is_paused(self):
        return self.paused

    def pause(self):
        self.commands.append("pause")
        self.playing, self.paused = False, True

    def resume(self):
        self.commands.append("resume")
        self.playing, self.paused = True, False

    def stop(self):
        self.commands.append("stop")
        self.playing = self.paused = False

    async def disconnect(self):
        pass


class WorkbenchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.environment = patch.dict(
            os.environ,
            {
                "WORKBENCH_CONTROL_KEY": KEY,
                "WEB_PUBLIC_URL": "http://127.0.0.1:8080",
                "WEB_SPOTIFY_MIRROR": "false",
            },
        )
        self.environment.start()
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "test.sqlite", Path(self.temp.name))
        self.vc = Voice()
        self.guild = SimpleNamespace(voice_client=self.vc)
        bot = SimpleNamespace(get_guild=lambda _: self.guild)
        config = SimpleNamespace(
            GUILD_ID=1, SPOTIFY_CLIENT_ID="test", SPOTIFY_CLIENT_SECRET="test", FFMPEG_PATH="ffmpeg"
        )
        self.music = MusicController(bot, config, self.store)
        self.volume = SimpleNamespace(volume=0.37, cleanup=lambda: None)
        self.music.source = PlaybackSource(self.volume)
        self.music.current = track("song")
        self.control = self.music.workbench
        self.control.active = True
        self.control.owner = object()
        self.control.fade_seconds = 0
        self.client = None

    async def asyncTearDown(self):
        if self.client:
            await self.client.close()
        self.store.db.close()
        self.temp.cleanup()
        self.environment.stop()

    async def website(self):
        self.control.owner = None
        self.music.enrich_playlists = AsyncMock()
        self.site = Website(self.music)
        self.client = TestClient(TestServer(self.site.app))
        await self.client.start_server()

    async def connect(self):
        ws = await self.client.ws_connect(
            "/api/workbench", headers={"Authorization": "Bearer " + KEY}
        )
        self.assertTrue((await ws.receive_json())["active"])
        return ws

    async def ack(self, ws):
        while True:
            data = await asyncio.wait_for(ws.receive_json(), 2)
            if data["type"] == "ack":
                return data

    async def test_fades_restore_volume_and_only_resume_owned_pause(self):
        await self.control.transition("deploying")
        self.assertEqual(self.vc.commands, ["pause"])
        self.assertEqual(self.volume.volume, 0.37)
        self.assertIs(self.control.paused_source, self.music.source)
        self.volume.volume = 0.62
        await self.control.transition("menu")
        self.assertEqual(self.vc.commands, ["pause", "resume"])
        self.assertEqual(self.volume.volume, 0.62)
        await self.control.transition("menu")
        self.assertEqual(len(self.vc.commands), 2)

    async def test_already_paused_music_is_left_paused(self):
        self.vc.pause()
        await self.control.transition("deploying")
        await self.control.transition("menu")
        self.assertEqual(self.vc.commands, ["pause"])
        self.assertIsNone(self.control.paused_source)

    async def test_default_fades_are_gradual_in_both_directions(self):
        control = self.music.workbench = WorkbenchControl(self.music)
        control.active, control.owner = True, object()
        delays, levels = [], []
        original_sleep = asyncio.sleep

        async def sample(delay):
            delays.append(delay)
            levels.append(self.volume.volume)
            await original_sleep(0)

        with patch('workbench_control.asyncio.sleep', sample):
            for cue in ('deploying', 'menu'):
                delays.clear()
                levels.clear()
                await control.transition(cue)
                self.assertAlmostEqual(sum(delays), 3.0)
                self.assertLessEqual(max(delays), 0.05)
                self.assertLessEqual(
                    max(abs(b - a) for a, b in pairwise(levels)), 0.37 * 0.05
                )
                self.assertEqual(levels, sorted(levels, reverse=cue == 'deploying'))
                self.assertEqual(self.volume.volume, 0.37)
        self.assertEqual(self.vc.commands, ['pause', 'resume'])

    async def test_manual_discord_or_website_action_cancels_fade_and_ownership(self):
        self.control.fade_seconds = 0.2
        started = asyncio.Event()
        original_sleep = asyncio.sleep

        async def fade_step(delay):
            started.set()
            await original_sleep(delay)

        with patch("workbench_control.asyncio.sleep", fade_step):
            task = asyncio.create_task(self.control.transition("deploying"))
            await started.wait()
            await self.music.control("pause", "friend")
            with self.assertRaises(ControlLost):
                await task
        self.assertFalse(self.control.active)
        self.assertEqual(self.control.reason, "manual")
        self.assertEqual(self.vc.commands, ["pause"])
        self.assertEqual(self.volume.volume, 0.37)

    async def test_replaced_track_is_never_paused_by_old_fade(self):
        original_sleep = asyncio.sleep

        async def replace(_delay):
            self.music.source = PlaybackSource(SimpleNamespace(volume=0.8, cleanup=lambda: None))
            await original_sleep(0)

        with patch("workbench_control.asyncio.sleep", replace), self.assertRaises(ControlLost):
            await self.control.transition("deploying")
        self.assertEqual(self.vc.commands, [])
        self.assertEqual(self.volume.volume, 0.37)
        self.assertEqual(self.music.source.source.volume, 0.8)

    async def test_cancellation_restores_volume_without_late_pause(self):
        self.control.fade_seconds = 0.3
        task = asyncio.create_task(self.control.transition("deploying"))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.volume.volume, 0.37)
        self.assertEqual(self.vc.commands, [])

    async def test_machine_key_only_unlocks_narrow_endpoint(self):
        await self.website()
        for headers in (
            {},
            {"Authorization": "Bearer wrong"},
            {"Authorization": "Bearer é"},
            {"Authorization": "Bearer " + KEY, "Origin": self.site.origin},
        ):
            with self.assertRaises(WSServerHandshakeError) as error:
                await self.client.ws_connect("/api/workbench", headers=headers)
            self.assertEqual(error.exception.status, 401)
        response = await self.client.get("/api/state", headers={"Authorization": "Bearer " + KEY})
        self.assertEqual(response.status, 401)
        ws = await self.connect()
        with self.assertRaises(WSServerHandshakeError) as conflict:
            await self.connect()
        self.assertEqual(conflict.exception.status, 409)
        await ws.send_json({"id": 1, "cue": "deploying"})
        self.assertTrue((await self.ack(ws))["owns_pause"])
        self.assertEqual(self.volume.volume, 0.37)
        await ws.close()

    async def test_disconnect_during_fade_restores_volume_and_prevents_pause(self):
        await self.website()
        self.control.fade_seconds = 0.5
        ws = await self.connect()
        await ws.send_json({"id": 1, "cue": "deploying"})
        async with asyncio.timeout(2):
            while self.control.saved_volume is None:
                await asyncio.sleep(0)
        await ws.close()
        async with asyncio.timeout(2):
            while self.control.owner is not None:
                await asyncio.sleep(0)
        self.assertEqual(self.vc.commands, [])
        self.assertEqual(self.volume.volume, 0.37)

    async def test_disabled_endpoint_and_malformed_or_duplicate_messages(self):
        await self.website()
        self.control.key = ""
        self.assertEqual((await self.client.get("/api/workbench")).status, 503)
        self.control.key = KEY
        for invalid in ("not json", '{"id":true,"cue":"menu"}', '{"id":1,"cue":"stop"}'):
            ws = await self.connect()
            await ws.send_str(invalid)
            await ws.receive()
            await ws.close()
            async with asyncio.timeout(2):
                while self.control.owner is not None:
                    await asyncio.sleep(0)
        self.assertEqual(self.vc.commands, [])

    async def test_configured_player_uses_one_fadeable_pcm_encode_path(self):
        class PCM(discord.AudioSource):
            def read(self):
                return b"\0" * 3840

            def cleanup(self):
                pass

        from test_controller import FakeDownloader

        source = PCM()
        played = []

        def play(audio, *, after, **kwargs):
            played.append((audio, kwargs))
            after(None)

        self.vc.play = play
        self.music.queue = [track("https://youtu.be/4tk1He_HFjE")]
        self.music.current = None
        with (
            patch("music_service.yt_dlp.YoutubeDL", FakeDownloader),
            patch("music_service.discord.FFmpegPCMAudio", return_value=source),
            patch("music_service.discord.FFmpegOpusAudio") as opus,
        ):
            await self.music.advance()
        self.assertEqual(len(played), 1)
        self.assertFalse(played[0][0].is_opus())
        self.assertEqual(played[0][1]["bitrate"], 96)
        opus.assert_not_called()
