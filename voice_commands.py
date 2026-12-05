"""Local, per-speaker voice commands. Audio stays in bounded memory, never on disk."""
from __future__ import annotations

import asyncio
import audioop
from collections import OrderedDict, deque
import logging
import io
import os
from pathlib import Path
import queue
import re
import threading
import time
import uuid
import wave

import discord
from discord import app_commands

ROOT = Path(__file__).parent
log = logging.getLogger(__name__)
WAKE = re.compile(
    r'\b(?:hey|hay)[\s,!.\-]*(?:kirbo|kirby|kerbo|curbo|carbo|kerbal|curb[\s-]+oh|cur[\s-]+bow)\b', re.I)
WINDOW = 10
MAX_DECODE_DELAY = 60
MAX_UTTERANCE = 12
CUE_SECONDS = 2.1
MIN_VOICE_LEVEL = 16
SOUND_NAME = 'Kirbo Poyo'
SPEECH_PROMPT = 'Kirbo.'
SAMPLE_SECONDS = 8


def speech_timing(samples):
    """End on a pause in actual speech, even when a microphone keeps sending noise."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    regions = get_speech_timestamps(samples, VadOptions(threshold=0.3, min_silence_duration_ms=500, speech_pad_ms=0))
    return (regions[0]['start'] / 16000 if regions else None,
            not regions or len(samples) - regions[-1]['end'] >= 16000 * 0.65)


def sample_files(pcm):
    """Build private diagnostic attachments in memory; never write recordings to disk."""
    mono = audioop.tomono(pcm, 2, 0.5, 0.5)
    converted, _ = audioop.ratecv(mono, 2, 1, 48000, 16000, None)
    files = []
    for name, data, channels, rate in (
        ('kirbo-received.wav', pcm, 2, 48000),
        ('kirbo-converted.wav', converted, 1, 16000),
    ):
        buffer = io.BytesIO()
        with wave.open(buffer, 'wb') as wav:
            wav.setnchannels(channels)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(data)
        buffer.seek(0)
        files.append(discord.File(buffer, filename=name))
    return files


def enabled():
    return os.getenv('VOICE_ENABLED', 'true').lower() == 'true'


def load_model():
    from faster_whisper import WhisperModel
    name = os.getenv('VOICE_MODEL', 'base.en')
    if name not in {'tiny.en', 'base.en', 'small.en'}:
        raise ValueError('VOICE_MODEL must be tiny.en, base.en, or small.en.')
    return WhisperModel(name, device='cpu', compute_type='int8', cpu_threads=2,
                       download_root=str(ROOT / 'data' / 'voice-models'))


def parse_command(text):
    text = text.strip(' \t\n.,!?')
    text = re.sub(r'^please\s+', '', text, flags=re.I)
    for pattern, action in (
        (r'(?:shuffle\s+(?:the\s+)?playlist|play\s+(?:the\s+)?playlist)\s+(.+)', 'playlist'),
        (r'(?:play\s+next|queue\s+next)\s+(.+)', 'playnext'),
        (r'(?:play|queue|add)\s+(.+)', 'play'),
    ):
        match = re.fullmatch(pattern, text, re.I)
        if match:
            return action, match[1].strip(' \t.,!?'), text.lower().startswith('shuffle')
    controls = {
        'skip': 'skip', 'skip song': 'skip', 'skip this song': 'skip', 'next': 'skip',
        'next song': 'skip', 'stop': 'stop', 'stop music': 'stop', 'stop playing': 'stop',
        'pause': 'pause', 'pause music': 'pause', 'pause the music': 'pause',
        'resume': 'resume', 'resume music': 'resume', 'continue': 'resume',
        'shuffle': 'shuffle', 'shuffle queue': 'shuffle', 'shuffle the queue': 'shuffle',
        'clear queue': 'clear', 'clear the queue': 'clear',
        'queue': 'queue', 'show queue': 'queue', 'what is in the queue': 'queue',
        'now playing': 'nowplaying', "what's playing": 'nowplaying',
        'what is playing': 'nowplaying', 'what song is this': 'nowplaying',
    }
    action = controls.get(text.lower())
    return (action, '', False) if action else None


class SpeechWorker(threading.Thread):
    """One inference worker, separate buffers for speakers, bounded backlog."""
    def __init__(self, model, emit):
        super().__init__(name='kirbo-speech', daemon=True)
        self.model, self.emit = model, emit
        self.incoming = queue.Queue(maxsize=250)
        self.stopped = threading.Event()
        self.speakers = {}
        self.preroll = OrderedDict()
        self.jobs = OrderedDict()
        self.finish_hints = queue.Queue(maxsize=32)
        self.finished = deque(maxlen=64)
        self.priorities = OrderedDict()
        self.job_lock = threading.Condition()
        self.decoder = threading.Thread(target=self.decode, name='kirbo-transcribe', daemon=True)

    def push(self, user_id, channel_id, pcm):
        if not self.stopped.is_set():
            try:
                self.incoming.put_nowait((user_id, channel_id, pcm, time.monotonic()))
            except queue.Full:
                pass  # Drop old conversation under load instead of delaying music or commands.

    def transcribe(self, speaker, final):
        import numpy as np
        samples = np.frombuffer(speaker['pcm'], dtype='<i2').astype(np.float32) / 32768
        started = speaker.get('started', speaker['last'])
        if len(samples) < 1600:
            self.emit(speaker['user'], speaker['channel'], '', final, speaker['token'], speaker['last'],
                      dict(duration=len(samples) / 16000, speech=0, short=True, started=started))
            return
        duration = len(samples) / 16000
        speech_start, quiet = speech_timing(samples)
        ended = not final and quiet
        if speech_start is not None:
            started = speaker.get('packet', speaker['last']) - duration + speech_start
        with self.job_lock:
            command_window = self.priorities.get((speaker['user'], speaker['channel']), 0)
        if not final and not ended and speaker['last'] <= command_window:
            return  # Already awake: wait for the complete request instead of decoding every partial.
        if len(samples) < 16000:
            samples = np.pad(samples, (1600, 3200))
        segments, info = self.model.transcribe(
            samples, language='en', beam_size=1, best_of=1, temperature=0,
            condition_on_previous_text=False, vad_filter=True,
            vad_parameters=dict(threshold=0.3, min_silence_duration_ms=500, speech_pad_ms=300),
            initial_prompt=SPEECH_PROMPT, no_repeat_ngram_size=3, max_new_tokens=96,
        )
        segments = list(segments)
        rejected = any(getattr(s, 'compression_ratio', 0) > 2.4 for s in segments)
        # Match Whisper's rule: reject only when BOTH speech and text confidence are low.
        text = ' '.join(s.text.strip() for s in segments
                        if (s.no_speech_prob <= 0.6 or s.avg_logprob >= -1.0)
                        and getattr(s, 'compression_ratio', 0) <= 2.4)
        if ended:
            try:
                self.finish_hints.put_nowait(((speaker['user'], speaker['channel']), speaker['token'], len(speaker['pcm'])))
            except queue.Full:
                pass
        final = final or ended
        if final:
            self.finished.append(speaker['token'])
        self.emit(speaker['user'], speaker['channel'], text, final, speaker['token'], speaker['last'],
                  dict(duration=duration, speech=getattr(info, 'duration_after_vad', 0), short=False,
                       rejected=rejected, started=started))

    def trim_finished(self):
        while True:
            try:
                key, token, size = self.finish_hints.get_nowait()
            except queue.Empty:
                return
            speaker = self.speakers.get(key)
            if not speaker or speaker['token'] != token:
                continue
            # Recognition runs separately; preserve speech that arrived after its snapshot.
            remaining = speaker['pcm'][size:]
            if remaining:
                self.speakers[key] = dict(speaker, pcm=bytearray(remaining), token=uuid.uuid4().hex,
                    started=speaker['packet'] - len(remaining) / 32000, preview=speaker['packet'])
            else:
                self.speakers.pop(key)
            self.preroll.pop(key, None)
            with self.job_lock:
                self.jobs.pop(token, None)

    def finish(self, key):
        speaker = self.speakers.pop(key)
        self.schedule(speaker, True)

    def schedule(self, speaker, final):
        with self.job_lock:
            # A final utterance supersedes any partial still waiting to be decoded.
            self.jobs[speaker['token']] = (dict(speaker, pcm=bytes(speaker['pcm'])), final)
            while len(self.jobs) > 32:
                self.jobs.popitem(last=False)
            self.job_lock.notify()

    def prioritize(self, user_id, channel_id, until):
        with self.job_lock:
            key = user_id, channel_id
            self.priorities.pop(key, None)
            if until > 0 and until + MAX_UTTERANCE + MAX_DECODE_DELAY > time.monotonic():
                self.priorities[key] = until
                while len(self.priorities) > 32:
                    self.priorities.popitem(last=False)

    def decode(self):
        while not self.stopped.is_set():
            with self.job_lock:
                if not self.jobs:
                    self.job_lock.wait(timeout=0.1)
                    continue
                now = time.monotonic()
                self.priorities = OrderedDict((key, until) for key, until in self.priorities.items()
                                              if until + MAX_UTTERANCE + MAX_DECODE_DELAY >= now)
                token = next((token for token, (speaker, _) in self.jobs.items()
                              if (speaker['user'], speaker['channel']) in self.priorities), next(iter(self.jobs)))
                speaker, final = self.jobs.pop(token)
            if speaker['token'] in self.finished:
                continue
            try:
                self.transcribe(speaker, final)
            except Exception:
                log.exception('Voice transcription failed; continuing to listen')

    def run(self):
        self.decoder.start()
        while not self.stopped.is_set():
            self.trim_finished()
            try:
                item = self.incoming.get(timeout=0.1)
            except queue.Empty:
                item = None
            try:
                now = time.monotonic()
                if item:
                    user, channel, pcm, received = item
                    if now - received > 2:
                        self.speakers.pop((user, channel), None)
                        continue
                    key = user, channel
                    # Discord omits silence packets. Preserve utterance boundaries even with a busy queue.
                    old = self.speakers.get(key)
                    if old and received - old['last'] > 0.65:
                        self.finish(key)
                    mono = audioop.tomono(pcm, 2, 0.5, 0.5)
                    recent = self.preroll.setdefault(key, deque(maxlen=10))
                    recent.append((mono, received))
                    self.preroll.move_to_end(key)
                    if len(self.preroll) > 32:
                        self.preroll.popitem(last=False)
                    speaking = audioop.rms(mono, 2) > MIN_VOICE_LEVEL
                    if speaking or key in self.speakers:
                        if key not in self.speakers and len(self.speakers) < 32:
                            self.speakers[key] = dict(user=user, channel=channel, pcm=bytearray(),
                                token=uuid.uuid4().hex, started=received, last=received, packet=received, preview=received, rate=None)
                            # Include quiet consonants immediately before the first louder frame.
                            mono = b''.join(data for data, stamp in recent if received - stamp <= 0.2)
                        speaker = self.speakers.get(key)
                        if speaker:
                            converted, speaker['rate'] = audioop.ratecv(mono, 2, 1, 48000, 16000, speaker['rate'])
                            gap = received - speaker['packet'] - len(converted) / 32000
                            if gap > 0.06:
                                speaker['pcm'].extend(b'\0\0' * int(min(gap, 0.65) * 16000))
                            speaker['pcm'].extend(converted)
                            speaker['packet'] = received
                            if speaking:
                                speaker['last'] = received
                            if len(speaker['pcm']) >= 16000 * 2 * MAX_UTTERANCE:
                                self.finish(key)
                            elif received - speaker['preview'] >= 0.5:
                                with self.job_lock:
                                    interval = 0.5 if self.priorities.get(key, 0) >= received else 1.5
                                if received - speaker['preview'] >= interval:
                                    speaker['preview'] = received
                                    self.schedule(speaker, False)
                for key, speaker in list(self.speakers.items()):
                    if time.monotonic() - speaker['last'] > 0.65:
                        self.finish(key)
            except Exception:
                # Do not print transcripts or raw audio in exception messages.
                log.exception('Voice recognition failed; continuing to listen')
                self.speakers.clear()
        self.speakers.clear()
        self.preroll.clear()
        self.decoder.join()
        self.jobs.clear()
        while not self.incoming.empty():
            try:
                self.incoming.get_nowait()
            except queue.Empty:
                break


class VoiceCommands:
    def __init__(self, bot, music, blacklist):
        self.bot, self.music, self.blacklist = bot, music, set(blacklist)
        self.ready = False
        self.worker = None
        self.start_task = None
        self.tasks = set()
        self.pending = {}
        self.busy = set()
        self.last_wake = {}
        self.last_cue = 0
        self.sound = None
        self.listen_lock = asyncio.Lock()
        self.cue_lock = asyncio.Lock()
        self.loop = None
        self.client_type = None
        self.checks = {}

    def configure_client(self):
        from discord.ext import voice_recv
        import voice_recv_dave
        if not voice_recv_dave.install():
            raise RuntimeError('Could not enable Discord voice decryption.')

        class ListeningClient(voice_recv.VoiceRecvClient):
            # The extension's stop() also stops receiving. Skip must only stop the song.
            def stop(self):
                self.stop_playing()

            def cleanup(self):
                self.stop_listening()
                super().cleanup()

            def _remove_ssrc(self, *, user_id):
                # Members can leave while the model is loading, before a reader exists.
                ssrc = self._id_to_ssrc.pop(user_id, None)
                if ssrc is not None:
                    if self._reader:
                        self._reader.speaking_timer.drop_ssrc(ssrc)
                    self._ssrc_to_id.pop(ssrc, None)

        self.client_type = ListeningClient

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def start(self):
        if enabled() and self.client_type and (self.start_task is None or self.start_task.done() and not self.ready):
            self.start_task = asyncio.create_task(self.prepare())

    async def prepare(self):
        try:
            self.loop = asyncio.get_running_loop()
            model = await asyncio.to_thread(load_model)
            sounds = await self.music.guild.fetch_soundboard_sounds()
            self.sound = next((s for s in sounds if s.name == SOUND_NAME and s.available), None)
            if not self.sound:
                self.sound = await self.music.guild.create_soundboard_sound(
                    name=SOUND_NAME, sound=(ROOT / 'assets' / 'poyo-kirby.mp3').read_bytes(),
                    reason='Hey Kirbo voice command acknowledgment',
                )
            def emit(*args):
                if not self.loop.is_closed():
                    self.loop.call_soon_threadsafe(self.transcript, *args)
            self.worker = SpeechWorker(model, emit)
            self.worker.start()
            self.ready = True
            log.info('Hey Kirbo is ready. Voice recognition runs locally; conversations are not saved.')
            await self.join_occupied()
        except Exception:
            log.exception('Voice activation could not start. See VOICE_SETUP.md; normal music commands still work.')

    async def join_occupied(self):
        if self.music.guild.voice_client:
            await self.listen(self.music.guild.voice_client)
            return
        try:
            channel = self.music.fallback_voice_channel(self.music.guild)
            member = next((m for m in channel.members if not m.bot), None)
            if member:
                await self.music.connect(member)
        except (ValueError, discord.DiscordException, OSError):
            log.exception('Could not join voice for Hey Kirbo. Use /listen in your voice channel.')

    async def listen(self, client):
        if not self.ready or not isinstance(client, self.client_type):
            return
        from discord.ext import voice_recv
        import voice_recv_dave
        async with self.listen_lock:
            if client.is_listening():
                return
            service = self

            class Sink(voice_recv.AudioSink):
                def wants_opus(self):
                    return False

                def write(self, user, data):
                    if user and not user.bot and user.id not in service.blacklist and data.pcm:
                        if user.id in service.checks:
                            service.loop.call_soon_threadsafe(service.check_audio, user.id, client.channel.id,
                                                             audioop.rms(data.pcm, 2), data.pcm, data.packet.timestamp)
                        service.worker.push(user.id, client.channel.id, data.pcm)

                def cleanup(self):
                    pass

            def after(error):
                if error:
                    log.error('Discord voice reception stopped (%s). Rejoin with /listen.', type(error).__name__)
            await voice_recv_dave.listen(client, Sink(), after=after)
            log.info('Listening for Hey Kirbo in channel %s', client.channel.id)

    def member(self, user_id, channel_id):
        guild = self.music.guild
        vc = guild.voice_client if guild else None
        if not self.ready or user_id in self.blacklist or not vc or not vc.is_connected() or vc.channel.id != channel_id:
            return None
        member = guild.get_member(user_id)
        if (not member or member.bot or not member.voice or member.voice.channel != vc.channel
                or member.voice.mute or member.voice.self_mute or member.voice.suppress):
            return None
        return member

    def check_audio(self, user_id, channel_id, level, pcm=b'', timestamp=None):
        check = self.checks.get(user_id)
        if check and check['channel'] == channel_id:
            check['packets'] += 1
            check['level'] = max(check['level'], level)
            if check['audio'] is not None and pcm:
                audio = check['audio']
                if check['origin'] is None:
                    check['origin'] = timestamp
                offset = (((timestamp - check['origin']) & 0xffffffff) * 4
                          if timestamp is not None else len(audio))
                end = min(offset + len(pcm), SAMPLE_SECONDS * 48000 * 4)
                if offset < end:
                    audio.extend(b'\0' * max(0, end - len(audio)))
                    audio[offset:end] = pcm[:end - offset]

    async def check_voice(self, member, *, timeout=15, sample=False):
        if member.id in self.checks:
            raise ValueError('Your voice check is already running.')
        vc = self.music.guild.voice_client
        bot_voice = getattr(getattr(self.music.guild, 'me', None), 'voice', None)
        if bot_voice and (bot_voice.deaf or bot_voice.self_deaf):
            return 'Kirbo is deafened. Right-click Kirbo in voice, turn off Server Deafen, then try again.', []
        import voice_recv_dave
        before = voice_recv_dave.summary()
        check = dict(channel=vc.channel.id, packets=0, level=0, heard=[], speech=0,
                     cue=None, wake=False, ignored=False, done=asyncio.Event(), rejected=False,
                     audio=bytearray() if sample else None, origin=None)
        self.checks[member.id] = check
        try:
            try:
                await asyncio.wait_for(check['done'].wait(), min(timeout, SAMPLE_SECONDS) if sample else timeout)
            except asyncio.TimeoutError:
                pass
        finally:
            self.checks.pop(member.id, None)
        if not check['packets']:
            return ('No decoded microphone audio reached Kirbo during your test. Make sure you and Kirbo are in '
                    'the same channel and Kirbo is undeafened. Try /stop, then /listen test:true to reconnect.'), []
        after = voice_recv_dave.summary()
        decrypt_errors = max(0, after['fail'] - before['fail'])
        decode_errors = max(0, after['undecodable'] - before['undecodable'])
        heard = ' / '.join(discord.utils.escape_markdown(s) for s in check['heard']) or 'No words recognized.'
        if decrypt_errors or decode_errors:
            outcome = 'Voice reception reported corrupt packets during this test. The transcription cannot be trusted.'
        elif check['rejected']:
            outcome = 'The recognizer produced repetitive/unreliable text. The words are not verified.'
        elif check['wake']:
            outcome = 'Wake phrase recognized.'
        elif not check['level']:
            outcome = 'Voice packets arrived, but only silence reached Kirbo during the test. Try /stop, then /listen test:true to reconnect.'
        elif check['level'] <= MIN_VOICE_LEVEL:
            outcome = 'Audio reached Kirbo, but the microphone signal was too quiet.'
        elif not check['speech']:
            outcome = 'Audio reached Kirbo, but the speech detector found no speech.'
        else:
            outcome = 'Audio reached Kirbo, but the recognized words did not match “Hey Kirbo”.'
        if check['ignored']:
            outcome += ' The result was ignored because you left the channel, were muted, or recognition was too far behind.'
        files = sample_files(bytes(check['audio'])) if check['audio'] else []
        detail = ('Listen to the attached received and converted samples. They contain only your opt-in test audio; '
                  'Kirbo kept them in memory and uploaded them to this private Discord reply.' if sample else
                  'This result is private. Kirbo does not save audio or write your words to its logs.')
        report = (f"{outcome}\nHeard: {heard}\nPoyo: {check['cue'] or 'not requested'}.\n"
                  f"Receive errors across this voice connection: {decrypt_errors} decryption, {decode_errors} Opus.\n{detail}")
        return report, files

    def transcript(self, user_id, channel_id, text, final, token, received, metrics=None):
        member = self.member(user_id, channel_id)
        now = time.monotonic()
        check = self.checks.get(user_id)
        if check and check['channel'] == channel_id:
            if text and text not in check['heard']:
                check['heard'] = (check['heard'] + [' '.join(text.split())[:180]])[-3:]
            check['speech'] = max(check['speech'], (metrics or {}).get('speech', 0))
            check['rejected'] |= (metrics or {}).get('rejected', False)
            check['wake'] |= bool(WAKE.search(text))
            check['ignored'] |= not member or now - received > MAX_DECODE_DELAY
            if check['audio'] is not None:
                return  # An opt-in recording test must not execute accidental voice commands.
        if not member or now - received > MAX_DECODE_DELAY or user_id in self.busy:
            return
        self.pending = {u: p for u, p in self.pending.items() if p['expires'] + MAX_UTTERANCE + MAX_DECODE_DELAY >= now}
        self.last_wake = {u: p for u, p in self.last_wake.items() if now - p[1] < MAX_DECODE_DELAY + MAX_UTTERANCE + WINDOW}
        wake = WAKE.search(text)
        pending = self.pending.get(user_id)
        if wake:
            previous = self.last_wake.get(user_id)
            if not previous or previous[0] != token:
                if previous and now - previous[1] < 2 or len(self.tasks) >= 16:
                    return
                self.last_wake[user_id] = token, now
                pending = dict(channel=channel_id, expires=now + WINDOW, token=token, opened=now)
                self.pending[user_id] = pending
                pending['cue'] = self.spawn(self.cue(user_id, channel_id))
                if self.worker:
                    self.worker.prioritize(user_id, channel_id, now + WINDOW + CUE_SECONDS)
            text = text[wake.end():]
        started = (metrics or {}).get('started', received)
        if (not final or not pending or pending['channel'] != channel_id or started > pending['expires']
                or token != pending['token'] and started < pending['opened']):
            return
        if not text.strip(' \t.,!?'):
            return
        command = parse_command(text)
        if command:
            self.pending.pop(user_id, None)
            if self.worker:
                self.worker.prioritize(user_id, channel_id, 0)
            self.busy.add(user_id)
            log.info('Voice command accepted: action=%s, member=%s', command[0], user_id)
            self.spawn(self.execute(user_id, channel_id, command, pending['cue']))
        elif not pending.get('hinted'):
            pending['hinted'] = True
            self.spawn(self.reply(channel_id, 'Try “Hey Kirbo, play [song]”, “play playlist [name]”, skip, pause, resume, or stop.'))

    def command_window_after_cue(self, user_id, channel_id):
        pending = self.pending.get(user_id)
        if pending and pending['channel'] == channel_id and pending['cue'] is asyncio.current_task():
            pending['expires'] = max(time.monotonic(), self.last_cue + CUE_SECONDS) + WINDOW
            if self.worker:
                self.worker.prioritize(user_id, channel_id, pending['expires'])

    async def cue(self, user_id, channel_id):
        async with self.cue_lock:
            if not self.member(user_id, channel_id) or time.monotonic() - self.last_cue < CUE_SECONDS:
                check = self.checks.get(user_id)
                if check and check['channel'] == channel_id:
                    check['cue'] = 'another poyo is already playing' if self.member(user_id, channel_id) else 'you left or became muted'
                    check['done'].set()
                self.command_window_after_cue(user_id, channel_id)
                return
            vc = self.music.guild.voice_client
            try:
                async with self.music.connect_lock:
                    if not self.member(user_id, channel_id):
                        return
                    await vc.channel.send_sound(self.sound)
                    self.last_cue = time.monotonic()
                    check = self.checks.get(user_id)
                    if check and check['channel'] == channel_id:
                        check['cue'] = 'sent to Discord; check your Soundboard Volume if you could not hear it'
                        check['done'].set()
            except (discord.DiscordException, OSError):
                check = self.checks.get(user_id)
                if check and check['channel'] == channel_id:
                    check['cue'] = 'failed; check Speak / Use Soundboard and that Kirbo is unmuted and undeafened'
                    check['done'].set()
                log.exception('Could not play the poyo cue. Check Use Soundboard, Speak, and that Kirbo is not deafened.')
            finally:
                self.command_window_after_cue(user_id, channel_id)

    async def reply(self, channel_id, message):
        channel = self.bot.get_channel(channel_id)
        if channel and channel.guild.id == self.music.config.GUILD_ID:
            try:
                await channel.send(message[:1900], allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
            except discord.DiscordException:
                log.warning('Could not send voice command feedback in channel %s', channel_id)

    async def execute(self, user_id, channel_id, command, cue):
        try:
            await cue
            member = self.member(user_id, channel_id)
            if not member:
                return
            action, query, shuffle = command
            actor = member.name
            if action in {'play', 'playnext'}:
                await self.music.add(query, member, actor, action == 'playnext')
            elif action == 'playlist':
                saved = self.music.store.playlist(query)
                if not saved:
                    saved = next((p for p in self.music.store.playlists()
                                  if re.sub(r'\W+', '', p['name']).casefold() == re.sub(r'\W+', '', query).casefold()), None)
                if not saved:
                    raise ValueError('Saved playlist not found. Say “play playlist” followed by its name on the website.')
                await self.music.enqueue_playlist(saved['tracks'], member, actor, shuffle)
                self.music.changed(actor, f"queued playlist {saved['name']} using voice")
            elif action == 'nowplaying':
                row = self.music.current
                await self.reply(channel_id, f"Currently playing: {row['title']}" if row else 'Nothing is playing.')
            elif action == 'queue':
                await self.reply(channel_id, '\n'.join(f"{i + 1}. {r['title']}" for i, r in enumerate(self.music.queue[:20])) or 'The queue is empty.')
            else:
                if action == 'stop':
                    await self.music.control(action, actor, member, disconnect=False)
                else:
                    await self.music.control(action, actor, member)
            confirmations = {'play': 'Added your song to the queue.', 'playnext': 'Your song will play next.',
                'playlist': 'Added the playlist to the queue.', 'skip': 'Skipped the song.', 'pause': 'Playback paused.',
                'resume': 'Playback resumed.', 'stop': 'Music stopped.', 'shuffle': 'Queue shuffled.', 'clear': 'Queue cleared.'}
            if action in confirmations:
                await self.reply(channel_id, confirmations[action])
        except ValueError as error:
            await self.reply(channel_id, str(error))
        except Exception:
            log.exception('Voice music command failed for member %s', user_id)
            await self.reply(channel_id, 'That voice command failed. Check the bot console or try the website.')
        finally:
            self.busy.discard(user_id)

    async def voice_state_update(self, member, before, after):
        if member.guild.id != self.music.config.GUILD_ID:
            return
        if member == member.guild.me and before.channel != after.channel:
            self.pending.clear()
        if (self.ready and not member.bot and member.id not in self.blacklist and before.channel != after.channel
                and isinstance(after.channel, discord.VoiceChannel) and after.channel != member.guild.afk_channel
                and not member.guild.voice_client):
            try:
                await self.music.connect(member)
            except (ValueError, discord.DiscordException, OSError):
                log.exception('Could not join the occupied voice channel for Hey Kirbo')

    async def close(self):
        self.ready = False
        if self.start_task and not self.start_task.done():
            self.start_task.cancel()
            await asyncio.gather(self.start_task, return_exceptions=True)
        if self.worker:
            self.worker.stopped.set()
        vc = self.music.guild.voice_client if self.music.guild else None
        if vc and self.client_type and isinstance(vc, self.client_type):
            vc.stop_listening()
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.worker:
            await asyncio.to_thread(self.worker.join)
        self.pending.clear()
        for check in self.checks.values():
            check['done'].set()
        self.checks.clear()


def setup(bot, music, blacklist):
    service = VoiceCommands(bot, music, blacklist)
    if enabled():
        try:
            service.configure_client()
            music.voice_commands = service
        except Exception:
            log.exception('Voice receive dependencies could not load. Run setup.bat; other commands remain available.')
    bot.add_listener(service.voice_state_update, 'on_voice_state_update')

    @bot.tree.command(name='listen', description='Join your voice channel and listen for Hey Kirbo.',
                      guilds=[discord.Object(id=music.config.GUILD_ID)])
    @app_commands.describe(test='Privately show what Kirbo hears when you say Hey Kirbo.',
                          sample='Opt in to an eight-second recording of ONLY your mic, attached to your private test reply.')
    async def listen(interaction: discord.Interaction, test: bool = False, sample: bool = False):
        if interaction.guild_id != music.config.GUILD_ID or interaction.user.id in service.blacklist:
            await interaction.response.send_message('This command is unavailable.', ephemeral=True)
            return
        if not enabled():
            await interaction.response.send_message('Voice activation is disabled. Set VOICE_ENABLED=true and restart Kirbo.', ephemeral=True)
            return
        if service.client_type is None:
            await interaction.response.send_message('Voice receive dependencies could not load. Run setup.bat and restart.', ephemeral=True)
            return
        if not interaction.user.voice or not isinstance(interaction.user.voice.channel, discord.VoiceChannel):
            await interaction.response.send_message('Join a voice channel first.', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            service.start()
            await service.start_task
            if not service.ready:
                raise ValueError('Voice activation needs setup. Check VOICE_SETUP.md and the bot console.')
            await music.connect(interaction.user)
            if test or sample:
                prompt = ('Private sample test started. Say “Testing one two three. Hey Kirbo.” Only your mic will be '
                          'captured for eight seconds and attached here for you to hear. Voice commands from you are paused during this test.' if sample else
                          'Voice check started. Say “Hey Kirbo” now. Only you can see the result; your audio will not be saved.')
                await interaction.edit_original_response(content=prompt)
                report, files = await service.check_voice(interaction.user, sample=sample)
                try:
                    await interaction.edit_original_response(content=report, attachments=files, allowed_mentions=discord.AllowedMentions.none())
                finally:
                    for file in files:
                        file.close()
            else:
                await interaction.edit_original_response(content='Listening for “Hey Kirbo” in your voice channel.')
        except (ValueError, discord.DiscordException, OSError) as error:
            await interaction.edit_original_response(content=str(error)[:1800])
    return service
