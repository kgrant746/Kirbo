"""Regress the davey 0.2 API mismatch that broke both sending and receiving."""
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from discord.gateway import DiscordVoiceWebSocket
from discord.voice_state import VoiceConnectionState


class VoiceEncryptionTests(unittest.IsolatedAsyncioTestCase):
    def websocket(self):
        ws = object.__new__(DiscordVoiceWebSocket)
        session = SimpleNamespace(protocol_version=1, prepare_transition=Mock(), execute_transition=Mock(return_value=True),
                                  process_welcome=Mock(), process_commit=Mock(return_value=True), set_passthrough_mode=Mock())
        ws._connection = SimpleNamespace(dave_session=session, dave_protocol_version=1, connected_user_ids={12, 13},
            user=SimpleNamespace(id=11), dave_pending_transitions={}, dave_downgraded=False,
            _recover_from_invalid_commit=AsyncMock())
        ws._hook = AsyncMock()
        ws.seq_ack = -1
        ws.send_transition_ready = AsyncMock()
        return ws, session

    async def test_key_transition_is_prepared_before_acknowledgment(self):
        ws, session = self.websocket()
        await ws.received_message(dict(op=ws.DAVE_PREPARE_TRANSITION, d=dict(transition_id=7, protocol_version=1)))
        session.prepare_transition.assert_called_once_with(7, 1)
        ws.send_transition_ready.assert_awaited_once_with(7)

    async def test_welcome_passes_actual_member_roster_and_prepares_keys(self):
        ws, session = self.websocket()
        await ws.received_binary_message(struct.pack('>HBH', 1, ws.MLS_WELCOME, 7) + b'welcome')
        session.process_welcome.assert_called_once()
        data, roster = session.process_welcome.call_args.args
        self.assertEqual(data, b'welcome')
        self.assertEqual(set(roster), {11, 12, 13})
        session.prepare_transition.assert_called_once_with(7, 1)
        ws._connection._recover_from_invalid_commit.assert_not_awaited()

    async def test_commit_prepares_replacement_keys(self):
        ws, session = self.websocket()
        await ws.received_binary_message(struct.pack('>HBH', 1, ws.MLS_ANNOUNCE_COMMIT_TRANSITION, 8) + b'commit')
        session.process_commit.assert_called_once_with(b'commit')
        session.prepare_transition.assert_called_once_with(8, 1)
        ws.send_transition_ready.assert_awaited_once_with(8)

    async def test_execute_transition_installs_the_prepared_keys(self):
        ws, session = self.websocket()
        state = ws._connection
        state.dave_pending_transitions[7] = 1
        await VoiceConnectionState._execute_transition(state, 7)
        session.execute_transition.assert_called_once_with(7)
        self.assertEqual(state.dave_pending_transitions, {})

    async def test_no_music_packet_is_sent_before_an_encryption_key_exists(self):
        vc = object.__new__(discord.VoiceClient)
        session = SimpleNamespace(can_encrypt=False, encrypt_opus=Mock(return_value=b'encrypted-opus'))
        vc._connection = SimpleNamespace(dave_session=session, can_encrypt=True)
        self.assertIsNone(vc._get_voice_packet(b'opus'))
        session.encrypt_opus.assert_not_called()
        session.can_encrypt = True
        vc.sequence, vc.timestamp, vc._connection.ssrc = 1, 960, 44
        vc._connection.mode = 'aead_xchacha20_poly1305_rtpsize'
        vc._encrypt_aead_xchacha20_poly1305_rtpsize = Mock(return_value=b'transport-packet')
        self.assertEqual(vc._get_voice_packet(b'opus'), b'transport-packet')
        session.encrypt_opus.assert_called_once_with(b'opus')


if __name__ == '__main__':
    unittest.main()
