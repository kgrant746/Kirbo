# Hey Kirbo voice commands

On the **bot computer**, pull the changes and run **start_bot.bat** as usual. It installs the new dependencies and downloads the local English speech model into `data/voice-models` on first start. No speech API account, API key, microphone device, or paid service is required. Windows needs the Microsoft Visual C++ 2015–2022 x64 runtime if loading CTranslate2 reports a missing DLL: https://aka.ms/vc14/vc_redist.x64.exe.

## Discord setup

1. Open **Team Rocket 2.0 → Server Settings → Roles → Kirbo → Permissions**. Enable **View Channels**, **Connect**, **Speak**, and **Use Soundboard**. Also allow **Send Messages** if you want errors and queue / now-playing answers in the voice channel's text chat. Channel overrides must allow these permissions too. Administrator is unnecessary.
2. Give Kirbo **Create Expressions** so it can upload the included `assets/poyo-kirby.mp3` once, named **Kirbo Poyo**. This uses one server soundboard slot. Alternatively, upload that file yourself under **Server Settings → Soundboard**, with the exact name **Kirbo Poyo**. Kirbo reuses that sound on later starts; it does not upload another copy. A full soundboard or denied upload is reported in the console and must be fixed before voice activation starts. You can remove Create Expressions after the sound has been created.
3. Run **start_bot.bat**, join a normal voice channel, and use **/listen**. Make sure Kirbo is **not deafened** or muted. You do not need to enable a new privileged intent in the Developer Portal.
4. Say **“Hey Kirbo”**, hear poyo, then say your command. You can also say **“Hey Kirbo, play Satellite by Guster”** in one sentence. The command window lasts ten seconds and belongs to the person who said the wake phrase. Say the wake phrase again for another command.

## Commands

| Say after “Hey Kirbo” | Result |
| --- | --- |
| `play Satellite Guster` | Searches YouTube and adds the song to the shared player |
| `play next Satellite Guster` | Adds it at the front of the waiting queue |
| `play playlist Road Trip` | Queues the saved Kirbo playlist named Road Trip |
| `shuffle playlist Road Trip` | Queues that saved playlist in shuffled order |
| `skip`, `pause`, `resume`, `stop` | Uses the same playback controls as Discord and the website |
| `shuffle queue`, `clear queue` | Changes the waiting queue |
| `show queue`, `what is playing` | Posts the answer in the voice channel's text chat |

Say saved playlist names as they appear on the website. Spoken Spotify URLs are not practical; import a Spotify playlist on the website first, then request it by its saved name. The normal `/playlist` command still accepts Spotify links.

## Listening behavior and privacy

Kirbo automatically joins an occupied, accessible, non-AFK voice channel on startup or when someone joins voice while Kirbo is disconnected. It stays in its existing channel when other people join elsewhere. **It can hear only the channel it has joined**, not every voice channel in the server. `/listen` explicitly joins your channel when normal player rules allow it. Spoken **“stop”** clears music but stays connected so you can say “Hey Kirbo” again. The existing `/stop` slash command clears music and disconnects, which stops listening; a later `/listen`, music request, or new person joining voice can reconnect it.

Speech recognition runs **on the bot computer**. Audio is temporarily buffered in memory, separately for each speaker, and discarded after recognition. There are no saved recordings, conversation transcripts, external transcription requests, or new public website endpoints. Normal music actions still appear in the existing activity log. Bots, blacklisted users, people outside the configured guild / channel, and stale commands are ignored. A wake phrase from one user cannot activate another user's command.

Recognition is not perfect: overlapping speech, quiet microphones, background music leaking into a microphone, accents, and unusual song names can cause misses. Speak clearly, pause briefly after the request, and use headphones to avoid feedback. A partial transcription checks for the wake phrase during a longer utterance; music changes wait for the end of your command. Other features do not wait on speech recognition. Under heavy simultaneous speech, excess audio is discarded instead of building an unlimited backlog. The bot computer's CPU affects recognition responsiveness.

The poyo cue uses Discord's native soundboard, so it can play over an existing song or while music is paused without replacing the music player. Multiple wake phrases close together share a cue rather than playing several overlapping sound effects. Discord clients with Soundboard Volume set to zero will not hear it.

## Settings and troubleshooting

Voice activation is enabled by default. To disable it, add `VOICE_ENABLED=false` to `.env` on the bot computer and restart. Optional `VOICE_MODEL=tiny.en` uses a lighter but less accurate model; `small.en` uses more resources for improved recognition. The default is `base.en`. Models are downloaded once per choice and cached locally; keep `data/` out of Git.

Look for **“Hey Kirbo is ready”** and **“Listening for Hey Kirbo in channel …”** in the bot console. If setup fails, normal music and website functions remain available. Check the preceding error for soundboard permissions / capacity or model download errors. After fixing it, run `/listen` to retry without restarting. If Discord voice reception stops, `/stop` then `/listen` establishes a fresh connection.

Discord's receive extension does not yet include released DAVE decryption. Requirements therefore include the receive extension plus a compatibility package pinned to the reviewed GitHub revision `bd6e5e956d0ce626e6f7da234890891cba3e9b87`. This uses discord.py's existing DAVE session; it does not disable encryption. Compatibility must still be verified in a real server call after updating Discord voice libraries. See https://github.com/imayhaveborkedit/discord-ext-voice-recv/issues/64 and https://github.com/omarthailand2231/voice-recv-dave.
