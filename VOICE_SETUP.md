# Hey Kirbo voice commands

On the **bot computer**, pull the changes and run **start_bot.bat** as usual. It installs the new dependencies and downloads the local English speech model into `data/voice-models` on first start. No speech API account, API key, microphone device, or paid service is required. Windows needs the Microsoft Visual C++ 2015–2022 x64 runtime if loading CTranslate2 reports a missing DLL: https://aka.ms/vc14/vc_redist.x64.exe.

## Discord setup

1. Open **Team Rocket 2.0 → Server Settings → Roles → Kirbo → Permissions**. Enable **View Channels**, **Connect**, **Speak**, and **Use Soundboard**. Also allow **Send Messages** if you want errors and queue / now-playing answers in the voice channel's text chat. Channel overrides must allow these permissions too. Administrator is unnecessary.
2. Give Kirbo **Create Expressions** so it can upload the included `assets/poyo-kirby.mp3` once, named **Kirbo Poyo**. This uses one server soundboard slot. Alternatively, upload that file yourself under **Server Settings → Soundboard**, with the exact name **Kirbo Poyo**. Kirbo reuses that sound on later starts; it does not upload another copy. A full soundboard or denied upload is reported in the console and must be fixed before voice activation starts. You can remove Create Expressions after the sound has been created.
3. Run **start_bot.bat** and join a normal voice channel. Kirbo automatically starts listening when connected; **/listen** is an optional way to summon it. Make sure Kirbo is **not deafened** or muted. You do not need to enable a new privileged intent in the Developer Portal. An existing Administrator role already includes the server permissions above; it does not override being deafened.
4. Say **“Hey Kirbo”**, hear poyo, then say your command. You can also say **“Hey Kirbo, play Satellite by Guster”** in one sentence. You have ten seconds after poyo to **begin** the command. The window belongs to the person who said the wake phrase. Say the wake phrase again for another command.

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

Kirbo posts a confirmation in the voice channel's text chat when it adds a song or playlist or changes playback. The console also logs `Voice command accepted: action=...` without logging the spoken request. Unknown filler words do not consume your command window.

The listening deadline uses **when speech was captured**, rather than when the computer finished transcribing it. A request started inside the window can finish recognition afterward. Commands from the person who woke Kirbo get processing priority over background conversation; incomplete requests are checked for a speech pause without repeatedly running full transcription. Short commands such as “pause” and “skip” are retained. Speech pauses end utterances even if the microphone continues sending background noise, and subsequent speech already received during recognition is preserved. Audio older than 60 seconds is ignored so a very old request cannot unexpectedly execute later. Slow processing is separate from the ten-second window for starting a request.

## Listening behavior and privacy

Kirbo joins voice when someone uses a music command or **`/listen`**. Starting the bot or someone entering or changing voice channels does not make a disconnected Kirbo join. Once connected, it automatically listens for **“Hey Kirbo”** in that channel. The optional target-user soundboard feature can still follow its configured member while Kirbo is already connected; it cannot summon a disconnected Kirbo. **It can hear only the channel it has joined**, not every voice channel in the server. Spoken **“stop”** clears music but stays connected so you can say “Hey Kirbo” again. The existing `/stop` slash command clears music and disconnects, which stops listening; use `/listen` or a music request to reconnect.

Speech recognition runs **on the bot computer**. Audio is temporarily buffered in memory, separately for each speaker, and discarded after recognition. Kirbo does not save recordings or write conversation transcripts to its logs, send speech to an external transcription service, or expose new public website endpoints. The optional private voice check described below shows only the requesting user's short test transcription. Normal music actions still appear in the existing activity log. Bots, blacklisted users, people outside the configured guild / channel, and stale commands are ignored. A wake phrase from one user cannot activate another user's command.

The optional **`/listen sample:true`** diagnostic is an explicit recording opt-in. It captures only the requesting user's Discord microphone stream for eight seconds, keeps it in bounded memory, and uploads two WAV files to that user's private Discord reply. `kirbo-received.wav` is the decoded audio as received from Discord; `kirbo-converted.wav` is that sample converted to the mono 16 kHz format used by speech recognition. No recording is written to the bot computer. This mode does not run your voice commands or play a wake cue; it lets you check whether the received sound is intelligible. Normal listening and `/listen test:true` do not create audio attachments.

Recognition is not perfect: overlapping speech, quiet microphones, background music leaking into a microphone, accents, and unusual song names can cause misses. Speak clearly, pause briefly after the request, and use headphones to avoid feedback. A partial transcription checks for the wake phrase during a longer utterance; music changes wait for the end of your command. Other features do not wait on speech recognition. Under heavy simultaneous speech, excess audio is discarded instead of building an unlimited backlog. The bot computer's CPU affects recognition responsiveness.

The poyo cue uses Discord's native soundboard, so it can play over an existing song or while music is paused without replacing the music player. Multiple wake phrases close together share a cue rather than playing several overlapping sound effects. Discord clients with Soundboard Volume set to zero will not hear it.

## Settings and troubleshooting

Voice activation is enabled by default. To disable it, add `VOICE_ENABLED=false` to `.env` on the bot computer and restart. Optional `VOICE_MODEL=tiny.en` uses a lighter but less accurate model; `small.en` uses more resources for improved recognition. The default is `base.en`. Models are downloaded once per choice and cached locally; keep `data/` out of Git.

Look for **“Hey Kirbo is ready”** and **“Listening for Hey Kirbo in channel …”** in the bot console. If setup fails, normal music and website functions remain available. Check the preceding error for soundboard permissions / capacity or model download errors. After fixing it, run `/listen` to retry without restarting. If Discord voice reception stops, `/stop` then `/listen` establishes a fresh connection.

If **Hey Kirbo is not responding**, run **`/listen test:true`**, then say **“Hey Kirbo”** after the private test prompt appears. Choose the `test` option and set it to True in Discord's slash-command picker. Kirbo shows a private result when it detects the wake phrase or the 15-second test window ends. It distinguishes no decoded audio, silence, a quiet microphone signal, speech rejected by VAD, an unmatched transcription, and Poyo delivery failure. If Discord accepted the cue but you heard nothing, check **User Settings → Voice & Video → Soundboard → Soundboard Volume** in your Discord client. Share the private result for troubleshooting; you do not need to post your `.env` or record a conversation. No one else's words appear in your test result.

If the words are entirely wrong, use **`/listen sample:true`** and say **“Testing one two three. Hey Kirbo.”** after its prompt. Listen to both private attachments. If both are garbled, the incoming connection or audio decoding is failing. If the received sample is clear but the converted sample is wrong, the audio conversion needs investigation. If both are clear, recognition needs investigation. The report includes decryption and Opus decode error counts for the whole voice connection during the test; those counts are not attributed to a particular speaker. An accepted VAD segment is not proof that intelligible speech reached recognition. Repetitive recognition output is rejected, and the prompt no longer lists command words that the model could echo.

Quiet audio now reaches recognition at a lower input threshold, with the preceding consonants retained. The speech detector uses a lower threshold for short wake phrases, and a transcription is no longer discarded solely because one of Whisper's two confidence scores is low. Common spellings such as “Hey Carbo” and “Hey Kerbal” are accepted as Kirbo; the full greeting and name are still required. These changes improve sensitivity but can also increase accidental activations from similar-sounding phrases.

## Voice library compatibility and silent music

**discord.py 2.7.1 and davey 0.2.0 are incompatible.** Davey 0.2 requires explicit encryption-key preparation and activation calls that discord.py 2.7.1 does not implement. This can break both outgoing music and incoming voice even though the voice handshake completes and Kirbo's speaking ring lights up. The earlier voice requirements paired those versions incorrectly.

Requirements now pin the matching discord.py upstream fix from [PR #10548](https://github.com/Rapptz/discord.py/pull/10548) at revision `283cafbd45f967fad61fbd14580dca1302122f34`, together with `davey==0.2.0`. This is a development build (`2.8.0a`), temporarily pinned to an exact revision pending a stable release. The receive extension additionally needs the DAVE receive compatibility package at revision `bd6e5e956d0ce626e6f7da234890891cba3e9b87`. These fixes use the existing encrypted DAVE session; encryption is not disabled. See also https://github.com/imayhaveborkedit/discord-ext-voice-recv/issues/64 and https://github.com/omarthailand2231/voice-recv-dave.

On the bot computer, stop the existing process, pull the changes, and run **start_bot.bat**. It installs the matching libraries automatically. A running Python process keeps its previously loaded libraries until restarted. The console now prints the loaded Discord / Davey versions at startup and a `Music output:` line when a track begins, including connection type, encryption readiness, and server-mute state. These lines contain no credentials. Test `/play` first, then test “Hey Kirbo”. Live Discord playback and microphone reception still require verification on that computer.

For isolation while troubleshooting, **start_music_only.bat** runs the same bot and website with voice activation disabled for that process. It selects the normal Discord voice client, skips the receiving extension setup and speech model, and does not edit `.env`. Stop the existing bot before using it; run **start_bot.bat** to return to normal operation. This isolates the optional listener; it does not replace the library compatibility fix above.
