import os
import re
import unittest

from server.net.opcodes import Tribulle

CLIENT_SOURCE = os.path.join(
    os.environ.get('TFM_CLIENT', os.path.join(os.path.dirname(__file__), '..', '..', 'tfm-client')), 'game', 'src'
)
CLIENT_PROTOCOL = os.path.join(
    os.environ.get('TFM_CLIENT', os.path.join(os.path.dirname(__file__), '..', '..', 'tfm-client')),
    'game',
    'src',
    'TribulleProtocolV3.as',
)

REPLIES = {
    'CONNECTION_INFO': 'InConnectionInfo',
    'CHANGE_GENDER_RESULT': 'InChangeGenderResult',
    'GENDER_CHANGED': 'InGenderChanged',
    'CHANGE_AVATAR_RESULT': 'InChangeAvatarResult',
    'AVATAR_CHANGED': 'InAvatarChanged',
    'ADD_FRIEND_RESULT': 'InAddFriendResult',
    'REMOVE_FRIEND_RESULT': 'InRemoveFriendResult',
    'OPEN_FRIEND_LIST_RESULT': 'InOpenFriendListResult',
    'CLOSE_FRIEND_LIST_RESULT': 'InCloseFriendListResult',
    'FRIEND_CONNECTED': 'InFriendConnected',
    'FRIEND_DISCONNECTED': 'InFriendDisconnected',
    'FRIEND_LIST': 'InFriendList',
    'FRIEND_UPDATED': 'InFriendUpdated',
    'FRIEND_ADDED': 'InFriendAdded',
    'FRIEND_REMOVED': 'InFriendRemoved',
    'ADD_IGNORE_RESULT': 'InAddToBlacklistResult',
    'REMOVE_IGNORE_RESULT': 'InRemoveFromBlacklistResult',
    'IGNORE_LIST': 'InBlacklistResult',
    'CHANNEL_MESSAGE_RESULT': 'InSendChannelMessageResult',
    'TRIBE_MESSAGE_RESULT': 'InSendTribeMessageResult',
    'WHISPER_RESULT': 'InSendWhisperResult',
    'JOIN_CHANNEL_RESULT': 'InJoinChannelResult',
    'LEAVE_CHANNEL_RESULT': 'InLeaveChannelResult',
    'CHANNEL_MEMBERS_RESULT': 'InListChannelMembersResult',
    'SILENCE_RESULT': 'InSetSilenceModeResult',
    'CHANNEL_JOINED': 'InChannelMemberJoined',
    'CHANNEL_LEFT': 'InChannelMemberLeft',
    'CHANNEL_MESSAGE': 'InChannelMessage',
    'WHISPER': 'InWhisperMessage',
    'PROPOSE_MARRIAGE_RESULT': 'InProposeMarriageResult',
    'ANSWER_MARRIAGE_RESULT': 'InAnswerMarriageResult',
    'DIVORCE_RESULT': 'InRequestDivorceResult',
    'MARRIAGE_PROPOSED': 'InMarriageProposed',
    'MARRIED': 'InMarriageCelebrated',
    'MARRIAGE_REFUSED': 'InMarriageRefused',
    'DIVORCED': 'InDivorced',
    'TRIBE_MESSAGE': 'InTribeChatMessage',
    'INVITE_TO_TRIBE_RESULT': 'InInviteToTribeResult',
    'ANSWER_TRIBE_INVITE_RESULT': 'InAnswerTribeInviteResult',
    'LEAVE_TRIBE_RESULT': 'InLeaveTribeResult',
    'CREATE_TRIBE_RESULT': 'InCreateTribeResult',
    'TRIBE_INVITATION': 'InTribeInvitation',
    'TRIBE_INVITE_ANSWERED': 'InTribeInviteAnswered',
    'TRIBE_MEMBER_CONNECTED': 'InTribeMemberConnected',
    'TRIBE_INFO': 'InTribeMemberInfo',
    'TRIBE_MEMBER_DISCONNECTED': 'InTribeMemberDisconnected',
    'TRIBE_MEMBER_JOINED': 'InTribeMemberJoined',
    'TRIBE_MEMBER_LEFT': 'InTribeMemberLeft',
    'TRIBE_MEMBER_KICKED': 'InTribeMemberKicked',
    'CHANGE_TRIBE_GREETING_RESULT': 'InChangeTribeMotdResult',
    'CHANGE_TRIBE_HOUSE_MAP_RESULT': 'InChangeTribeHouseMapResult',
    'KICK_TRIBE_MEMBER_RESULT': 'InKickTribeMemberResult',
    'OPEN_TRIBE_RESULT': 'InOpenTribeInterfaceResult',
    'CLOSE_TRIBE_RESULT': 'InCloseTribeInterfaceResult',
    'ASSIGN_TRIBE_RANK_RESULT': 'InAssignTribeRankResult',
    'CHANGE_RANK_PERMISSION_RESULT': 'InChangeRankPermissionResult',
    'RENAME_TRIBE_RANK_RESULT': 'InRenameTribeRankResult',
    'ADD_TRIBE_RANK_RESULT': 'InAddTribeRankResult',
    'DELETE_TRIBE_RANK_RESULT': 'InDeleteTribeRankResult',
    'SWAP_TRIBE_RANKS_RESULT': 'InSwapTribeRanksResult',
    'TRIBE_RANK_CHANGED': 'InTribeMemberRankChanged',
    'TRIBE_GREETING_CHANGED': 'InTribeMotdChanged',
    'DESIGNATE_TRIBE_CHIEF_RESULT': 'InTransferLeadershipResult',
    'DISSOLVE_TRIBE_RESULT': 'InDissolveTribeResult',
    'TRIBE': 'InTribeSettingsChanged',
    'TRIBE_MEMBER_UPDATED': 'InTribeMemberSettingsChanged',
    'TRIBE_HISTORY_RESULT': 'InTribeHistoryResult',
}
REQUESTS = {
    'CHANGE_AVATAR': 'TribulleIntParamRequest',
    'ADD_FRIEND': 'OutAddFriend',
    'REMOVE_FRIEND': 'OutRemoveFriend',
    'OPEN_FRIEND_LIST': 'OutOpenFriendList',
    'CLOSE_FRIEND_LIST': 'OutCloseFriendList',
    'ADD_IGNORE': 'OutAddToBlacklist',
    'REMOVE_IGNORE': 'OutRemoveFromBlacklist',
    'REQUEST_IGNORE_LIST': 'OutRequestBlacklist',
    'SEND_CHANNEL_MESSAGE': 'OutSendChannelMessage',
    'SEND_TRIBE_MESSAGE': 'OutSendTribeMessage',
    'SEND_WHISPER': 'OutSendWhisper',
    'JOIN_CHANNEL': 'OutJoinChannel',
    'LEAVE_CHANNEL': 'OutLeaveChannel',
    'CHANNEL_MEMBERS': 'OutListChannelMembers',
    'SET_SILENCE': 'OutSetSilenceMode',
    'PROPOSE_MARRIAGE': 'OutProposeMarriage',
    'ANSWER_MARRIAGE': 'OutAnswerMarriageProposal',
    'REQUEST_DIVORCE': 'OutRequestDivorce',
    'INVITE_TO_TRIBE': 'OutInviteToTribe',
    'ANSWER_TRIBE_INVITE': 'OutAnswerTribeInvite',
    'LEAVE_TRIBE': 'OutLeaveTribe',
    'CREATE_TRIBE': 'OutCreateTribe',
    'CHANGE_TRIBE_GREETING': 'OutChangeTribeMotd',
    'CHANGE_TRIBE_HOUSE_MAP': 'OutChangeTribeHouseMap',
    'KICK_TRIBE_MEMBER': 'OutKickTribeMember',
    'OPEN_TRIBE': 'OutOpenTribeInterface',
    'CLOSE_TRIBE': 'OutCloseTribeInterface',
    'ASSIGN_TRIBE_RANK': 'OutAssignTribeRank',
    'CHANGE_RANK_PERMISSION': 'OutChangeRankPermission',
    'RENAME_TRIBE_RANK': 'OutRenameTribeRank',
    'ADD_TRIBE_RANK': 'OutAddTribeRank',
    'SWAP_TRIBE_RANKS': 'OutSwapTribeRanks',
    'DESIGNATE_TRIBE_CHIEF': 'OutTransferTribeLeadership',
    'DISSOLVE_TRIBE': 'OutDissolveTribe',
}
# requests whose decompiled class names got swapped by a client update: found by the method that sends them
SENT_BY = {
    'CHANGE_GENDER': ('GenderSettings', 'sendGenderChangeRequest'),
    'DELETE_TRIBE_RANK': ('TribeModel', 'deleteTribeRank'),
    'TRIBE_HISTORY': ('TribeModel', 'requestTribeHistoryPage'),
}


@unittest.skipUnless(os.path.isfile(CLIENT_PROTOCOL), 'tfm-client not found next to tfm-server')
class TribulleIdsTest(unittest.TestCase):
    """Tribulle 2 ids must match the client's TribulleProtocolV3 tables."""

    @classmethod
    def setUpClass(cls):
        with open(CLIENT_PROTOCOL, encoding='utf-8', errors='replace') as f:
            source = f.read()
        incoming = source[source.index('function creePaquetEntrant') : source.index('function traiterPaquetEntrant')]
        cls.replies = {
            name: int(a or b)
            for a, b, name in re.findall(
                r'(?:(\d+) == packetId|packetId == (\d+))\)\s*\{\s*inPacket = new (\w+)\(', incoming
            )
        }
        last = re.search(r'packetId != (\d+)\)\s*\{[^}]*\}\s*inPacket = new (\w+)\(', incoming)
        cls.replies[last[2]] = int(last[1])
        cls.requests = {name: int(code) for name, code in re.findall(r'outPacket is (\w+):\s*return (\d+);', source)}

    def test_replies(self):
        for constant, name in REPLIES.items():
            self.assertEqual(getattr(Tribulle, constant), self.replies[name], constant)

    def test_requests(self):
        for constant, name in REQUESTS.items():
            self.assertEqual(getattr(Tribulle, constant), self.requests[name], constant)

    def test_requests_found_by_sender(self):
        for constant, (source, method) in SENT_BY.items():
            with open(os.path.join(CLIENT_SOURCE, source + '.as'), encoding='utf-8', errors='replace') as f:
                body = f.read().split(f'function {method}(', 1)[1]
            name = re.search(r'sendForumPacket\(new (\w+)\(', body)[1]
            self.assertEqual(getattr(Tribulle, constant), self.requests[name], constant)


if __name__ == '__main__':
    unittest.main()
