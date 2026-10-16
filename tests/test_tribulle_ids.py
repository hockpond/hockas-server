import os
import re
import unittest

import support  # noqa: F401  (puts server/ on the path)
from opcodes import Tribulle

CLIENT_PROTOCOL = os.path.join(os.environ.get('TFM_CLIENT', os.path.join(os.path.dirname(__file__), '..', '..',
                                                                         'tfm-client')),
                               'game', 'src', 'TribulleProtocolV3.as')

REPLIES = {
    'CONNECTION_INFO': 'InConnectionInfo', 'CHANGE_GENDER_RESULT': 'InChangeGenderResult',
    'GENDER_CHANGED': 'InGenderChanged', 'CHANGE_AVATAR_RESULT': 'InChangeAvatarResult',
    'AVATAR_CHANGED': 'InAvatarChanged', 'ADD_FRIEND_RESULT': 'InAddFriendResult',
    'REMOVE_FRIEND_RESULT': 'InRemoveFriendResult', 'OPEN_FRIEND_LIST_RESULT': 'InOpenFriendListResult',
    'CLOSE_FRIEND_LIST_RESULT': 'InCloseFriendListResult', 'FRIEND_CONNECTED': 'InFriendConnected',
    'FRIEND_DISCONNECTED': 'InFriendDisconnected', 'FRIEND_LIST': 'InFriendList', 'FRIEND_UPDATED': 'InFriendUpdated',
    'FRIEND_ADDED': 'InFriendAdded', 'FRIEND_REMOVED': 'InFriendRemoved', 'ADD_IGNORE_RESULT': 'InAddToBlacklistResult',
    'REMOVE_IGNORE_RESULT': 'InRemoveFromBlacklistResult', 'IGNORE_LIST': 'InBlacklistResult',
    'CHANNEL_MESSAGE_RESULT': 'InSendChannelMessageResult', 'TRIBE_MESSAGE_RESULT': 'InSendTribeMessageResult',
    'WHISPER_RESULT': 'InSendWhisperResult', 'JOIN_CHANNEL_RESULT': 'InJoinChannelResult',
    'LEAVE_CHANNEL_RESULT': 'InLeaveChannelResult', 'CHANNEL_MEMBERS_RESULT': 'InListChannelMembersResult',
    'SILENCE_RESULT': 'InSetSilenceModeResult', 'CHANNEL_JOINED': 'InChannelMemberJoined',
    'CHANNEL_LEFT': 'InChannelMemberLeft', 'CHANNEL_MESSAGE': 'InChannelMessage', 'WHISPER': 'InWhisperMessage',
    'PROPOSE_MARRIAGE_RESULT': 'InProposeMarriageResult', 'ANSWER_MARRIAGE_RESULT': 'InAnswerMarriageResult',
    'DIVORCE_RESULT': 'InRequestDivorceResult', 'MARRIAGE_PROPOSED': 'InMarriageProposed',
    'MARRIED': 'InMarriageCelebrated', 'MARRIAGE_REFUSED': 'InMarriageRefused', 'DIVORCED': 'InDivorced',
}
REQUESTS = {
    'CHANGE_GENDER': 'TribulleByteParamRequest', 'CHANGE_AVATAR': 'TribulleIntParamRequest',
    'ADD_FRIEND': 'OutAddFriend', 'REMOVE_FRIEND': 'OutRemoveFriend', 'OPEN_FRIEND_LIST': 'OutOpenFriendList',
    'CLOSE_FRIEND_LIST': 'OutCloseFriendList', 'ADD_IGNORE': 'OutAddToBlacklist',
    'REMOVE_IGNORE': 'OutRemoveFromBlacklist', 'REQUEST_IGNORE_LIST': 'OutRequestBlacklist',
    'SEND_CHANNEL_MESSAGE': 'OutSendChannelMessage', 'SEND_TRIBE_MESSAGE': 'OutSendTribeMessage',
    'SEND_WHISPER': 'OutSendWhisper', 'JOIN_CHANNEL': 'OutJoinChannel', 'LEAVE_CHANNEL': 'OutLeaveChannel',
    'CHANNEL_MEMBERS': 'OutListChannelMembers', 'SET_SILENCE': 'OutSetSilenceMode',
    'PROPOSE_MARRIAGE': 'OutProposeMarriage', 'ANSWER_MARRIAGE': 'OutAnswerMarriageProposal',
    'REQUEST_DIVORCE': 'OutRequestDivorce',
}


@unittest.skipUnless(os.path.isfile(CLIENT_PROTOCOL), 'tfm-client not found next to tfm-server')
class TribulleIdsTest(unittest.TestCase):
    """Tribulle 2 ids must match the client's TribulleProtocolV3 tables."""

    @classmethod
    def setUpClass(cls):
        with open(CLIENT_PROTOCOL, encoding='utf-8', errors='replace') as f:
            source = f.read()
        incoming = source[source.index('function creePaquetEntrant'):source.index('function traiterPaquetEntrant')]
        cls.replies = {name: int(a or b) for a, b, name in
                       re.findall(r'(?:(\d+) == packetId|packetId == (\d+))\)\s*\{\s*inPacket = new (\w+)\(',
                                  incoming)}
        cls.requests = {name: int(code) for name, code in re.findall(r'outPacket is (\w+):\s*return (\d+);', source)}

    def test_replies(self):
        for constant, name in REPLIES.items():
            self.assertEqual(getattr(Tribulle, constant), self.replies[name], constant)

    def test_requests(self):
        for constant, name in REQUESTS.items():
            self.assertEqual(getattr(Tribulle, constant), self.requests[name], constant)


if __name__ == '__main__':
    unittest.main()
