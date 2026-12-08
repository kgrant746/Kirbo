import asyncio
import array
import math
import io
import threading
import time
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from voice_commands import MAX_DECODE_DELAY, SAMPLE_SECONDS, SpeechWorker, VoiceCommands, WAKE, parse_command


class ParserTests(unittest.TestCase):
    def test_music_commands_keep_song_and_playlist_names(self):
        for words, expected in (
            ('play Satellite Guster', ('play', 'Satellite Guster', False)),
            ('Please play next Satellite!', ('playnext', 'Satellite', False)),
            ('play playlist Road Trip', ('playlist', 'Road Trip', False)),
            ('shuffle the playlist Road Trip.', ('playlist', 'Road Trip', True)),
            ('skip this song', ('skip', '', False)),
            ('pause', ('pause', '', False)),
            ('resume', ('resume', '', False)),
            ('stop', ('stop', '', False)),
            ('shuffle the queue', ('shuffle', '', False)),
            ('clear queue', ('clear', '', False)),
            ('what is playing?', ('nowplaying', '', False)),
            ('show queue', ('queue', '', False)),
        ):
            with self.subTest(words=words):
                self.assertEqual(parse_command(words), expected)
        for text in ('I told him to stop', 'play', 'delete every playlist', 'run something'):
            self.assertIsNone(parse_command(text))

    def test_wake_requires_both_words(self):
        for text in ('Hey Kirbo', 'Hey, Kirbo!', 'hey kirby, play Satellite', 'Hay Kerbo',
                     'Hey Carbo', 'Hey Kerbal', 'Heykirbo', 'Hey! Kirbo', 'Hey, cur bow'):
            self.assertIsNotNone(WAKE.search(text))
        for text in ('Kirbo play this', 'hey everyone', 'play Kirby music', 'they kirbo'):
            self.assertIsNone(WAKE.search(text))

    def test_worker_bounds_memory_and_discards_audio_on_shutdown(self):
        worker = SpeechWorker(Mock(), Mock())
        for i in range(1000):
            worker.push(i, 4, b'\0' * 3840)
        self.assertEqual(worker.incoming.qsize(), 250)
        worker.stopped.set()
        worker.run()
        self.assertTrue(worker.incoming.empty())
        self.assertFalse(worker.speakers)

    def test_worker_keeps_speakers_separate_and_never_transcribes_silence(self):
        emitted = []
        done = threading.Event()
        def emit(*args):
            emitted.append(args)
            if len(emitted) == 2:
                done.set()
        model = Mock()
        model.transcribe.return_value = ([SimpleNamespace(text='Hey Kirbo', no_speech_prob=0.01, avg_logprob=-0.1)], None)
        worker = SpeechWorker(model, emit)
        samples = array.array('h', (int(3000 * math.sin(i / 5)) for i in range(48000)))
        pcm = array.array('h', (v for v in samples for _ in range(2))).tobytes()
        worker.start()
        try:
            worker.push(1, 4, pcm)
            worker.push(2, 4, pcm)
            worker.push(3, 4, b'\0' * 3840)
            self.assertTrue(done.wait(8))
            self.assertEqual({r[0] for r in emitted}, {1, 2})
            self.assertTrue(all(r[3] for r in emitted))
            self.assertNotEqual(emitted[0][4], emitted[1][4])
        finally:
            worker.stopped.set()
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())

    def test_short_wake_is_not_rejected_by_an_extra_confidence_gate(self):
        emitted = Mock()
        model = Mock()
        model.transcribe.return_value = ([
            SimpleNamespace(text='Hey Kirbo', no_speech_prob=0.05, avg_logprob=-1.2),
        ], SimpleNamespace(duration_after_vad=0.8))
        worker = SpeechWorker(model, emitted)
        worker.transcribe(dict(pcm=b'\1\0' * 16000, user=1, channel=4, token='wake', last=1), True)
        self.assertEqual(emitted.call_args.args[2], 'Hey Kirbo')
        model.transcribe.return_value = ([
            SimpleNamespace(text='Hey Kirbo', no_speech_prob=0.9, avg_logprob=-1.5),
        ], SimpleNamespace(duration_after_vad=0))
        worker.transcribe(dict(pcm=b'\1\0' * 16000, user=1, channel=4, token='wake', last=1), True)
        self.assertEqual(emitted.call_args.args[2], '')

    def test_quiet_speech_reaches_recognition(self):
        done = threading.Event()
        model = Mock()
        model.transcribe.return_value = ([
            SimpleNamespace(text='Hey Kirbo', no_speech_prob=0.01, avg_logprob=-0.1),
        ], SimpleNamespace(duration_after_vad=0.6))
        worker = SpeechWorker(model, lambda *args: done.set())
        samples = array.array('h', (int(75 * math.sin(i / 5)) for i in range(48000)))
        pcm = array.array('h', (v for v in samples for _ in range(2))).tobytes()
        self.assertLess(max(abs(s) for s in samples), 160)
        worker.start()
        try:
            worker.push(1, 4, pcm)
            self.assertTrue(done.wait(5), 'Quiet speech used to be discarded before Whisper could hear it')
        finally:
            worker.stopped.set()
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())

    def test_repetitive_hallucination_is_not_dispatched_as_a_command(self):
        emitted, model = Mock(), Mock()
        model.transcribe.return_value = ([SimpleNamespace(text='Hey Kirbo pause ' + 'pause ' * 35,
            no_speech_prob=0.01, avg_logprob=-0.1, compression_ratio=7)], SimpleNamespace(duration_after_vad=1))
        worker = SpeechWorker(model, emitted)
        worker.transcribe(dict(pcm=b'\1\0' * 16000, user=1, channel=4, token='wake', last=1), True)
        self.assertEqual(emitted.call_args.args[2], '')
        self.assertTrue(emitted.call_args.args[6]['rejected'])
        options = model.transcribe.call_args.kwargs
        self.assertNotIn('pause', options.get('initial_prompt', ''))
        self.assertEqual(options['no_repeat_ngram_size'], 3)

    def test_short_pause_command_reaches_whisper(self):
        emitted, model = Mock(), Mock()
        model.transcribe.return_value = ([SimpleNamespace(text='Pause.', no_speech_prob=0.01, avg_logprob=-0.1)],
                                        SimpleNamespace(duration_after_vad=0.25))
        worker = SpeechWorker(model, emitted)
        worker.transcribe(dict(pcm=b'\1\0' * 4000, user=1, channel=4, token='pause', last=1), True)
        self.assertEqual(emitted.call_args.args[2], 'Pause.')

    def test_noise_after_speech_ends_utterance_without_losing_the_next_sentence(self):
        emitted, model = Mock(), Mock()
        model.transcribe.return_value = ([SimpleNamespace(text='Hey Kirbo', no_speech_prob=0.01, avg_logprob=-0.1)],
                                        SimpleNamespace(duration_after_vad=1))
        worker = SpeechWorker(model, emitted)
        prefix, later = b'\1\0' * 32000, b'\2\0' * 8000
        snapshot = dict(pcm=prefix, user=1, channel=4, token='wake', last=10, packet=10, started=8, preview=10, rate=None)
        worker.speakers[1, 4] = dict(snapshot, pcm=bytearray(prefix + later), packet=10.5)
        with patch('voice_commands.speech_timing', return_value=(0.1, True)):
            worker.transcribe(snapshot, False)
        self.assertTrue(emitted.call_args.args[3], 'A speech pause must finalize even while noise packets continue')
        worker.trim_finished()
        remaining = worker.speakers[1, 4]
        self.assertEqual(remaining['pcm'], later)
        self.assertNotEqual(remaining['token'], 'wake')
        self.assertIn('wake', worker.finished)

    def test_old_finish_hint_cannot_trim_a_new_utterance(self):
        worker = SpeechWorker(Mock(), Mock())
        worker.speakers[1, 4] = dict(token='new', pcm=bytearray(b'new speech'))
        worker.finish_hints.put_nowait(((1, 4), 'old', 100))
        worker.trim_finished()
        self.assertEqual(worker.speakers[1, 4]['pcm'], b'new speech')

    def test_armed_speaker_does_not_spend_whisper_time_on_incomplete_requests(self):
        emitted, model = Mock(), Mock()
        worker = SpeechWorker(model, emitted)
        now = time.monotonic()
        worker.prioritize(1, 4, now + 10)
        speaker = dict(pcm=b'\1\0' * 32000, user=1, channel=4, token='request', last=now, packet=now)
        with patch('voice_commands.speech_timing', return_value=(0, False)):
            worker.transcribe(speaker, False)
        model.transcribe.assert_not_called()
        emitted.assert_not_called()

    def test_armed_speakers_command_has_priority_over_background_conversation(self):
        worker = SpeechWorker(Mock(), Mock())
        worker.jobs['conversation'] = (dict(user=2, channel=4, token='conversation'), True)
        worker.jobs['command'] = (dict(user=1, channel=4, token='command'), True)
        worker.prioritize(1, 4, time.monotonic() + 10)
        seen = []
        def transcribe(speaker, final):
            seen.append(speaker['token'])
            worker.stopped.set()
        worker.transcribe = transcribe
        worker.decode()
        self.assertEqual(seen, ['command'])

    def test_slow_recognition_does_not_cut_off_another_speakers_audio(self):
        decoding, release = threading.Event(), threading.Event()
        model = Mock()
        def transcribe(*args, **kwargs):
            decoding.set()
            release.wait(5)
            return [], None
        model.transcribe.side_effect = transcribe
        worker = SpeechWorker(model, Mock())
        worker.start()
        pcm = array.array('h', [1500, 1500] * 48000).tobytes()
        try:
            worker.push(1, 4, pcm)
            self.assertTrue(decoding.wait(3))
            worker.push(2, 4, pcm)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                with worker.job_lock:
                    captured = any(s['user'] == 2 and final for s, final in worker.jobs.values())
                if captured:
                    break
                time.sleep(0.02)
            self.assertTrue(captured, 'Audio capture must continue while the recognizer is busy')
        finally:
            release.set()
            worker.stopped.set()
            worker.join(timeout=5)
        self.assertFalse(worker.is_alive())


class VoiceCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.channel = SimpleNamespace(id=4, send=AsyncMock(), send_sound=AsyncMock())
        self.vc = SimpleNamespace(channel=self.channel, is_connected=lambda: True)
        self.members = {i: SimpleNamespace(id=i, name=f'friend{i}', bot=False,
            voice=SimpleNamespace(channel=self.channel, mute=False, self_mute=False, suppress=False)) for i in (1, 2, 3)}
        self.guild = SimpleNamespace(id=42, voice_client=self.vc, get_member=self.members.get)
        self.channel.guild = self.guild
        self.music = SimpleNamespace(guild=self.guild, config=SimpleNamespace(GUILD_ID=42),
            connect_lock=asyncio.Lock(), connect=AsyncMock(), add=AsyncMock(), control=AsyncMock(), changed=Mock(),
            enqueue_playlist=AsyncMock(), store=SimpleNamespace(playlist=Mock(return_value=None), playlists=lambda: []))
        self.bot = SimpleNamespace(get_channel=lambda ident: self.channel if ident == 4 else None)
        self.service = VoiceCommands(self.bot, self.music, {3})
        self.service.ready = True
        self.service.sound = object()

    def say(self, user, text, *, final=True, token='utterance', channel=4, received=None):
        self.service.transcript(user, channel, text, final, token, received or time.monotonic())

    async def drain(self):
        while self.service.tasks:
            await asyncio.gather(*self.service.tasks)

    async def asyncTearDown(self):
        await self.drain()
        await self.service.close()

    async def test_inline_command_plays_cue_once_and_reuses_controller(self):
        self.say(1, 'Hey Kirbo, play Satellite Guster', final=False)
        self.music.add.assert_not_awaited()
        self.say(1, 'Hey Kirbo, play Satellite Guster')
        await self.drain()
        self.channel.send_sound.assert_awaited_once_with(self.service.sound)
        self.music.add.assert_awaited_once_with('Satellite Guster', self.members[1], 'friend1', False)
        self.say(1, 'Hey Kirbo, play Satellite Guster')
        await self.drain()
        self.assertEqual(self.music.add.await_count, 1)

    async def test_only_woken_speaker_can_issue_next_utterance(self):
        self.say(1, 'Hey Kirbo')
        self.say(2, 'stop', token='other')
        self.say(1, 'pause', token='follow-up')
        await self.drain()
        self.music.control.assert_awaited_once_with('pause', 'friend1', self.members[1])
        self.say(1, 'stop', token='without-a-new-wake')
        await self.drain()
        self.assertEqual(self.music.control.await_count, 1)

    async def test_filler_after_wake_does_not_consume_the_command_window(self):
        self.say(1, 'Hey Kirbo')
        self.say(1, 'Uh', token='filler')
        self.say(1, 'play Gangnam Style', token='command')
        await self.drain()
        self.music.add.assert_awaited_once_with('Gangnam Style', self.members[1], 'friend1', False)

    async def test_command_started_in_window_can_finish_after_deadline(self):
        self.say(1, 'Hey Kirbo')
        await self.drain()
        now = time.monotonic()
        self.service.pending[1]['opened'] = now - 3
        self.service.pending[1]['expires'] = now - 1
        saved = dict(name='Christmas', tracks=[{'query': 'song'}])
        self.music.store.playlist.return_value = saved
        self.service.transcript(1, 4, 'Play playlist Christmas.', True, 'command', now, dict(started=now - 2))
        await self.drain()
        self.music.enqueue_playlist.assert_awaited_once_with(saved['tracks'], self.members[1], 'friend1', False)

    async def test_slow_recognition_does_not_expire_a_command_spoken_in_time(self):
        self.say(1, 'Hey Kirbo')
        await self.drain()
        now = time.monotonic()
        self.service.pending[1].update(opened=now - 30, expires=now - 17)
        self.service.transcript(1, 4, 'Play Gangnam Style.', True, 'slow-command', now - 18,
                                dict(started=now - 20))
        await self.drain()
        self.music.add.assert_awaited_once_with('Gangnam Style', self.members[1], 'friend1', False)

    async def test_listening_deadline_allows_the_poyo_to_finish(self):
        self.say(1, 'Hey Kirbo')
        await self.drain()
        self.assertGreater(self.service.pending[1]['expires'] - time.monotonic(), 11.8)

    async def test_audio_ending_before_wake_is_not_a_new_command(self):
        self.say(1, 'Hey Kirbo')
        await self.drain()
        old = self.service.pending[1]['opened'] - 1
        self.service.transcript(1, 4, 'Stop', True, 'earlier-speech', old, dict(started=old - 1))
        await self.drain()
        self.music.control.assert_not_awaited()

    async def test_expired_wake_and_stale_audio_do_nothing(self):
        self.say(1, 'Hey Kirbo')
        self.service.pending[1]['expires'] = time.monotonic() - 1
        self.say(1, 'stop', token='late')
        self.say(2, 'Hey Kirbo stop', token='stale', received=time.monotonic() - MAX_DECODE_DELAY - 1)
        await self.drain()
        self.music.control.assert_not_awaited()

    async def test_blacklisted_muted_and_wrong_channel_speakers_are_denied(self):
        self.say(3, 'Hey Kirbo stop')
        self.say(1, 'Hey Kirbo stop', channel=100)
        self.members[2].voice.self_mute = True
        self.say(2, 'Hey Kirbo stop')
        await self.drain()
        self.music.control.assert_not_awaited()
        self.channel.send_sound.assert_not_awaited()

    async def test_departure_after_wake_prevents_command(self):
        self.say(1, 'Hey Kirbo stop')
        self.members[1].voice = None
        await self.drain()
        self.music.control.assert_not_awaited()
        self.channel.send_sound.assert_not_awaited()

    async def test_saved_playlist_queue_is_shared_and_supports_shuffle(self):
        saved = dict(name='Road Trip', tracks=[{'query': 'song'}])
        self.music.store.playlist.return_value = saved
        self.say(1, 'Hey Kirbo shuffle playlist Road Trip')
        await self.drain()
        self.music.enqueue_playlist.assert_awaited_once_with(saved['tracks'], self.members[1], 'friend1', True)

    async def test_spoken_stop_keeps_the_listener_connected(self):
        self.say(1, 'Hey Kirbo stop')
        await self.drain()
        self.music.control.assert_awaited_once_with('stop', 'friend1', self.members[1], disconnect=False)

    async def test_two_speakers_can_add_songs_concurrently(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def add(*args):
            if self.music.add.await_count == 2:
                entered.set()
            await release.wait()
        self.music.add.side_effect = add
        self.say(1, 'Hey Kirbo play first')
        self.say(2, 'Hey Kirbo play second', token='two')
        await asyncio.wait_for(entered.wait(), 3)
        release.set()
        await self.drain()
        self.assertEqual(self.music.add.await_count, 2)

    async def test_failed_command_allows_next_command(self):
        self.music.control.side_effect = ValueError('Playback is unavailable.')
        self.say(1, 'Hey Kirbo pause')
        await self.drain()
        self.assertFalse(self.service.busy)
        self.channel.send.assert_awaited_once()

    async def test_skip_client_does_not_stop_voice_reception(self):
        with patch('voice_recv_dave.install', return_value=True):
            self.service.configure_client()
        client = object.__new__(self.service.client_type)
        client.stop_playing, client.stop_listening = Mock(), Mock()
        client.stop()
        client.stop_playing.assert_called_once()
        client.stop_listening.assert_not_called()
        client._id_to_ssrc, client._ssrc_to_id, client._reader = {1: 10}, {10: 1}, None
        client._remove_ssrc(user_id=1)
        self.assertEqual(client._ssrc_to_id, {})

    async def test_prepare_reuses_existing_sound_and_does_not_duplicate_it(self):
        sound = SimpleNamespace(name='Kirbo Poyo', available=True)
        self.guild.fetch_soundboard_sounds = AsyncMock(return_value=[sound])
        self.guild.create_soundboard_sound = AsyncMock()
        self.service.listen = AsyncMock()
        with patch('voice_commands.load_model', return_value=Mock()):
            await self.service.prepare()
        self.assertIs(self.service.sound, sound)
        self.guild.create_soundboard_sound.assert_not_awaited()
        self.service.listen.assert_awaited_once_with(self.vc)

    async def test_members_joining_or_switching_channels_do_not_summon_kirbo(self):
        self.guild.voice_client = None
        self.guild.me = object()
        self.members[1].guild = self.guild
        for before in (None, SimpleNamespace(id=7)):
            await self.service.voice_state_update(self.members[1], SimpleNamespace(channel=before),
                                                  SimpleNamespace(channel=self.channel))
        self.music.connect.assert_not_awaited()

    async def test_startup_does_not_join_an_occupied_channel(self):
        self.guild.voice_client = None
        self.guild.fetch_soundboard_sounds = AsyncMock(return_value=[SimpleNamespace(name='Kirbo Poyo', available=True)])
        self.service.listen = AsyncMock()
        with patch('voice_commands.load_model', return_value=Mock()):
            await self.service.prepare()
        self.assertTrue(self.service.ready)
        self.music.connect.assert_not_awaited()
        self.service.listen.assert_not_awaited()

    async def test_private_voice_check_reports_only_requesters_words_and_cue(self):
        result = asyncio.create_task(self.service.check_voice(self.members[1], timeout=1))
        await asyncio.sleep(0)
        self.service.check_audio(2, 4, 2000)
        self.service.check_audio(1, 5, 3000)
        self.assertEqual(self.service.checks[1]['packets'], 0)
        self.service.check_audio(1, 4, 500)
        self.say(2, 'a private conversation', token='someone-else')
        self.say(1, 'Hey Carbo')
        report, files = await result
        self.assertIn('Wake phrase recognized', report)
        self.assertIn('Hey Carbo', report)
        self.assertIn('sent to Discord', report)
        self.assertNotIn('private conversation', report)
        self.assertNotIn(1, self.service.checks)
        self.assertEqual(files, [])

    async def test_private_voice_check_explains_no_audio_without_recording(self):
        report, files = await self.service.check_voice(self.members[1], timeout=0.01)
        self.assertIn('No decoded microphone audio', report)
        self.assertFalse(self.service.checks)

    async def test_private_voice_check_separates_vad_miss_from_unmatched_words(self):
        for text, speech, expected in (
            ('', 0, 'speech detector found no speech'),
            ('Hello world', 1, 'did not match'),
        ):
            result = asyncio.create_task(self.service.check_voice(self.members[1], timeout=0.03))
            await asyncio.sleep(0)
            self.service.check_audio(1, 4, 500)
            self.service.transcript(1, 4, text, True, 'test', time.monotonic(), dict(speech=speech))
            report, files = await result
            self.assertIn(expected, report)

    async def test_private_voice_check_explains_deafened_bot(self):
        self.guild.me = SimpleNamespace(voice=SimpleNamespace(deaf=True, self_deaf=False))
        report, files = await self.service.check_voice(self.members[1], timeout=0.01)
        self.assertIn('Kirbo is deafened', report)
        self.assertFalse(self.service.checks)

    async def test_opt_in_audio_sample_is_private_bounded_and_keeps_packet_timing(self):
        result = asyncio.create_task(self.service.check_voice(self.members[1], timeout=0.03, sample=True))
        await asyncio.sleep(0)
        first, second = b'\1\0' * 1920, b'\2\0' * 1920
        self.service.check_audio(2, 4, 200, b'\3\0' * 1920, 1000)
        self.service.check_audio(1, 5, 200, b'\4\0' * 1920, 1000)
        self.service.check_audio(1, 4, 200, first, 0xfffffc40)
        self.service.check_audio(1, 4, 200, second, 960)
        # Huge timestamp jumps must not allocate an unbounded buffer.
        self.service.check_audio(1, 4, 200, b'\5\0' * 1920, 48000 * 1000)
        self.say(1, 'Hey Kirbo stop')
        self.music.control.assert_not_awaited()
        report, files = await result
        try:
            self.assertEqual(len(files), 2)
            with wave.open(files[0].fp, 'rb') as wav:
                self.assertEqual((wav.getframerate(), wav.getnchannels()), (48000, 2))
                self.assertEqual(wav.readframes(wav.getnframes()), first + b'\0' * 3840 + second)
                self.assertLessEqual(wav.getnframes(), SAMPLE_SECONDS * 48000)
            with wave.open(files[1].fp, 'rb') as wav:
                self.assertEqual((wav.getframerate(), wav.getnchannels()), (16000, 1))
            self.assertIn('opt-in test audio', report)
            self.assertFalse(self.service.checks)
            self.channel.send_sound.assert_not_awaited()
        finally:
            for file in files:
                file.close()

    async def test_normal_voice_check_never_records_audio(self):
        result = asyncio.create_task(self.service.check_voice(self.members[1], timeout=0.01))
        await asyncio.sleep(0)
        self.service.check_audio(1, 4, 100, b'\1\0' * 1920, 1000)
        self.assertIsNone(self.service.checks[1]['audio'])
        report, files = await result
        self.assertEqual(files, [])

    async def test_corrupt_packets_are_not_reported_as_verified_speech(self):
        def stats():
            return dict(fail=0, undecodable=0 if not self.service.checks else 25)
        with patch('voice_recv_dave.summary', side_effect=stats):
            result = asyncio.create_task(self.service.check_voice(self.members[1], timeout=0.01))
            await asyncio.sleep(0)
            self.service.check_audio(1, 4, 100)
            # The final summary is taken after the temporary check entry is removed.
            with patch('voice_recv_dave.summary', return_value=dict(fail=0, undecodable=25)):
                report, files = await result
        self.assertIn('corrupt packets', report)
        self.assertIn('25 Opus', report)


if __name__ == '__main__':
    unittest.main()
