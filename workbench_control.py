"""Authenticated shared-player control for Tarkov Workbench; fades stay on this host."""

import asyncio
import logging
import os
import re
import secrets

from aiohttp import WSMsgType, web

log = logging.getLogger(__name__)

class ControlLost(Exception):
    """A user command or a replaced track superseded automatic control."""


class WorkbenchControl:
    def __init__(self, music):
        self.music = music
        self.key = os.getenv("WORKBENCH_CONTROL_KEY", "").strip()
        if self.key and not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", self.key):
            raise ValueError(
                "WORKBENCH_CONTROL_KEY must be a random URL-safe key of 32–256 characters."
            )
        self.owner = None
        self.active = False
        self.reason = ""
        self.paused_source = None
        self.saved_volume = None
        self.changed_event = asyncio.Event()
        self.fade_seconds = 3.0
        self.ws = None

    def authorize(self, request):
        if not self.key:
            raise web.HTTPServiceUnavailable(reason="Workbench control is not configured.")
        if request.headers.get("Origin") or not secrets.compare_digest(
            request.headers.get("Authorization", "").encode("utf-8", errors="replace"),
            ("Bearer " + self.key).encode("ascii"),
        ):
            raise web.HTTPUnauthorized(reason="Invalid Workbench control key.")

    def snapshot(self):
        vc = self.music.guild.voice_client if self.music.guild else None
        return {
            "type": "state",
            "version": 1,
            "active": self.active,
            "reason": self.reason,
            "playing": bool(vc and vc.is_playing()),
            "paused": bool(vc and vc.is_paused()),
            "owns_pause": self.paused_source is not None,
        }

    def restore_volume(self):
        if self.saved_volume is not None:
            volume, original = self.saved_volume
            volume.volume = original
            self.saved_volume = None

    def manual_override(self):
        if self.owner is not None:
            self.active, self.reason = False, "manual"
            self.paused_source = None
            self.restore_volume()
            self.changed_event.set()

    def changed(self):
        if self.owner is not None:
            self.changed_event.set()

    async def close(self):
        if self.ws is not None and not self.ws.closed:
            await self.ws.close(code=1001, message=b"Kirbo shutting down")

    async def transition(self, cue):
        if not self.active:
            raise ControlLost()
        music = self.music
        lease = self.owner
        vc = music.guild.voice_client if music.guild else None
        source = music.source
        if not vc or not vc.is_connected() or not source or music.loading:
            return "unchanged"
        if cue == "deploying":
            if not vc.is_playing():
                return "unchanged"
        elif self.paused_source is not source or not vc.is_paused():
            return "unchanged"
        volume = source.source
        if not hasattr(volume, "volume"):
            raise ValueError("Restart Kirbo with WORKBENCH_CONTROL_KEY configured to enable fades.")
        original = volume.volume
        self.saved_volume = (volume, original)

        def check():
            if (
                not self.active
                or self.owner is not lease
                or music.source is not source
                or music.guild.voice_client is not vc
                or not vc.is_connected()
            ):
                raise ControlLost()

        try:
            check()
            if cue == "menu":
                volume.volume = 0
                vc.resume()
                music.paused = False
                self.paused_source = None
            steps = max(1, round(self.fade_seconds / 0.05))
            for step in range(1, steps + 1):
                await asyncio.sleep(self.fade_seconds / steps)
                check()
                volume.volume = original * (step / steps if cue == "menu" else 1 - step / steps)
            check()
            if cue == "deploying":
                vc.pause()
                music.paused = True
                self.paused_source = source
            music.changed(
                "Workbench",
                "faded and paused for raid"
                if cue == "deploying"
                else "resumed with fade after raid",
            )
            return "paused" if cue == "deploying" else "resumed"
        finally:
            self.restore_volume()

    async def socket(self, request):
        self.authorize(request)
        if self.owner is not None:
            raise web.HTTPConflict(reason="Another Workbench already controls Kirbo.")
        owner = self.owner = object()
        self.active, self.reason = True, ""
        ws = web.WebSocketResponse(heartbeat=10, max_msg_size=2048, compress=False)
        self.ws = ws
        self.changed_event.clear()
        publisher = command = None

        async def publish():
            while not ws.closed:
                await self.changed_event.wait()
                self.changed_event.clear()
                await ws.send_json(self.snapshot())

        async def execute(data):
            action = "cancelled"
            try:
                action = await self.transition(data["cue"])
            except ControlLost:
                self.active = False
                self.reason = self.reason or "track_changed"
            except Exception:
                log.exception("Kirbo Workbench transition failed")
                self.active, self.reason = False, "error"
            await ws.send_json(dict(self.snapshot(), type="ack", id=data["id"], action=action))

        try:
            await ws.prepare(request)
            await ws.send_json(self.snapshot())
            publisher = asyncio.create_task(publish())
            last_id = 0
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    break
                try:
                    data = message.json()
                except ValueError:
                    await ws.close(code=1008, message=b"Invalid control JSON")
                    break
                if (
                    not isinstance(data, dict)
                    or type(data.get("id")) is not int
                    or not last_id < data["id"] <= 2**31 - 1
                    or data.get("cue") not in {"deploying", "menu"}
                    or (command and not command.done())
                ):
                    await ws.close(code=1008, message=b"Invalid control message")
                    break
                last_id = data["id"]
                command = asyncio.create_task(execute(data))
        finally:
            self.active = False
            self.restore_volume()
            tasks = [task for task in (command, publisher) if task is not None]
            for task in tasks:
                task.cancel()
            try:
                await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                # aiohttp can cancel a disconnected request again while its tasks are draining.
                if self.owner is owner:
                    self.restore_volume()
                    self.active, self.owner, self.paused_source = False, None, None
                    self.ws = None
            if not ws.closed and ws.prepared:
                await ws.close()
        return ws
