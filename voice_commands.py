"""Local, per-speaker voice commands. Audio stays in bounded memory, never on disk."""
from __future__ import annotations

import asyncio
import audioop
from collections import OrderedDict
import logging
import os
from pathlib import Path
import queue
import re
import threading
import time
import uuid

import discord
from discord import app_commands

ROOT = Path(__file__).parent
log = logging.getLogger(__name__)
WAKE = re.compile(r'\b(?:hey|hay)[\s,]+(?:kirbo|kirby|kerbo|curbo|curb oh|cur bow)\b', re.I)
WINDOW = 10
SOUND_NAME = 'Kirbo Poyo'
SPEECH_PROMPT = 'Kirbo music commands: Hey Kirbo. Play, play next, play playlist, skip, stop, pause, resume, shuffle, clear queue.'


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
        self.jobs = OrderedDict()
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
        if len(samples) < 6400:
            return
        segments, _ = self.model.transcribe(
            samples, language='en', beam_size=1, best_of=1, temperature=0,
            condition_on_previous_text=False, vad_filter=True,
            initial_prompt=SPEECH_PROMPT,
        )
        text = ' '.join(s.text.strip() for s in segments
                        if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0)
        if text:
            self.emit(speaker['user'], speaker['channel'], text, final, speaker['token'], speaker['last'])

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

    def decode(self):
        while not self.stopped.is_set():
            with self.job_lock:
                if not self.jobs:
                    self.job_lock.wait(timeout=0.1)
                    continue
                _, (speaker, final) = self.jobs.popitem(last=False)
            try:
                self.transcribe(speaker, final)
            except Exception:
                log.exception('Voice transcription failed; continuing to listen')

    def run(self):
        self.decoder.start()
        while not self.stopped.is_set():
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
                    speaking = audioop.rms(mono, 2) > 160
                    if speaking or key in self.speakers:
                        if key not in self.speakers and len(self.speakers) < 32:
                            self.speakers[key] = dict(user=user, channel=channel, pcm=bytearray(),
                                token=uuid.uuid4().hex, last=received, packet=received, preview=received, rate=None)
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
                            if len(speaker['pcm']) >= 16000 * 2 * 12:
                                self.finish(key)
                            elif received - speaker['preview'] >= 1.5:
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

    def transcript(self, user_id, channel_id, text, final, token, received):
        member = self.member(user_id, channel_id)
        now = time.monotonic()
        if not member or now - received > WINDOW or user_id in self.busy:
            return
        self.pending = {u: p for u, p in self.pending.items() if p['expires'] >= now}
        self.last_wake = {u: p for u, p in self.last_wake.items() if now - p[1] < 30}
        wake = WAKE.search(text)
        pending = self.pending.get(user_id)
        if wake:
            previous = self.last_wake.get(user_id)
            if not previous or previous[0] != token:
                if previous and now - previous[1] < 2 or len(self.tasks) >= 16:
                    return
                self.last_wake[user_id] = token, now
                pending = dict(channel=channel_id, expires=now + WINDOW, token=token)
                self.pending[user_id] = pending
                pending['cue'] = self.spawn(self.cue(user_id, channel_id))
            text = text[wake.end():]
        if not final or not pending or pending['channel'] != channel_id or pending['expires'] < now:
            return
        if not text.strip(' \t.,!?'):
            return
        command = parse_command(text)
        self.pending.pop(user_id, None)
        if command:
            self.busy.add(user_id)
            self.spawn(self.execute(user_id, channel_id, command, pending['cue']))
        else:
            self.spawn(self.reply(channel_id, 'Try “Hey Kirbo, play [song]”, “play playlist [name]”, skip, pause, resume, or stop.'))

    async def cue(self, user_id, channel_id):
        async with self.cue_lock:
            if not self.member(user_id, channel_id) or time.monotonic() - self.last_cue < 2.1:
                return
            vc = self.music.guild.voice_client
            try:
                async with self.music.connect_lock:
                    if not self.member(user_id, channel_id):
                        return
                    await vc.channel.send_sound(self.sound)
                    self.last_cue = time.monotonic()
            except (discord.DiscordException, OSError):
                log.exception('Could not play the poyo cue. Check Use Soundboard, Speak, and that Kirbo is not deafened.')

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
    async def listen(interaction: discord.Interaction):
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
            await interaction.edit_original_response(content='Listening for “Hey Kirbo” in your voice channel.')
        except (ValueError, discord.DiscordException, OSError) as error:
            await interaction.edit_original_response(content=str(error)[:1800])
    return service
