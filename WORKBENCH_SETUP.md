# Raid music control from Tarkov Workbench

Kirbo remains on its existing computer. Workbench sends small authenticated raid/menu events through the existing website; Kirbo fades and pauses/resumes the shared Discord player for everyone listening. No Discord bot token or extra Discord permissions are given to Workbench.

## Deploy

1. Upload these project changes to your GitHub repository. On the bot computer, stop Kirbo, pull the update, and keep the existing website/tunnel configuration.
2. Generate a private key on your own computer: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Add `WORKBENCH_CONTROL_KEY=your-generated-key` to the bot computer's `.env`. Keep the key and `.env` out of Git.
3. Start Kirbo normally with `start_bot.bat`. The website must remain enabled. Keep its listener on loopback and use the existing HTTPS tunnel; no new public port or OAuth redirect is required.
4. Install Workbench's updated requirements. In Workbench Settings, set Kirbo website URL (normally `https://kirbo.bot`) and the same control key, then save. The key is encrypted with Windows DPAPI in Workbench's user-data directory.
5. Start some music, then enable **Control Kirbo** beside **Control Spotify**. Run & Debug reports connection, raid/menu actions, manual takeover and failures.

## Behavior

Fade-in and fade-out each last three seconds, with volume updated every 50 ms. Deploy the matching Workbench update as well, so its acknowledgement timeout accommodates the longer fades. Existing URL/key settings do not need changing.

Two positive deployment detections trigger a fade-out, pause, and immediate normal-volume restoration while paused. Returning to the recognized menu navigation resumes only a pause owned by this Workbench connection, beginning at zero and fading to the normal volume. Music already paused by a person is never resumed automatically. Your personal Discord volume settings are untouched.

Any valid manual pause/resume/skip/stop command through Discord or the website cancels automation and switches Workbench's checkbox off, including redundant pause/resume requests. Adding songs to the queue does not cancel automation. Only one Workbench connection can control Kirbo at a time. A lost connection disables control; reconnect explicitly with the checkbox. Disabling or closing Workbench restores any in-progress fade and leaves playback where it is, without an extra resume.

With the key configured, playback uses normalized PCM through Discord's native Opus encoder at 96 kbps instead of encoding in FFmpeg. Audio is still encoded once; the bot computer performs the fade. Without a key, the original FFmpeg Opus path remains in use. Restart Kirbo after configuring/removing the key. Existing playlists, queue behavior, normalization and website login controls are preserved. The machine key grants only the bounded `/api/workbench` channel, not general website access.

## Verification

Run `venv\Scripts\python.exe -m unittest discover -s tests -v`. Automated checks use fake voice playback and temporary databases; they do not start the bot, connect to Discord or alter real music. Test real shared playback, both fade directions, manual commands during a fade, connection loss, and normal volume after closing Workbench on the deployed bot. Compare bot CPU/audio stability with the new encode path; game capture remains in Workbench's single existing monitor.

For failures, check both Run & Debug and Kirbo's console. HTTP 503 means the key is not configured; 401 means the keys do not match; 409 means another Workbench owns the connection. A tunnel error means the website is unavailable. Do not paste keys into logs or issue reports.
