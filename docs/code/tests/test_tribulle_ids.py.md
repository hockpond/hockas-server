# tests/test_tribulle_ids.py

What this file does: a cross-check between this server and the decompiled game client. The server's Tribulle message ids (in `server/net/opcodes.py`, class `Tribulle`) are hand-copied numbers; this test reads the client's ActionScript source (`TribulleProtocolV3.as` and two other files from a sibling `tfm-client` checkout), extracts the client's own id tables with regular expressions, and asserts that every server constant matches. If the client source is not present, the test is skipped.

## Where it fits

| Item | Detail |
|---|---|
| Code under test | `server/net/opcodes.py` class `Tribulle` (only the constants named in the tables below) |
| Users of those constants | `server/social/tribulle.py`, `server/social/friends.py`, `server/social/chat.py`, `server/social/handlers.py`, `server/tribes/requests.py`, and tests such as `tests/test_server.py`, `tests/test_social.py`, `tests/test_tribes.py` |
| External input | the decompiled client at `$TFM_CLIENT/game/src/` (default `../tfm-client` next to this repo): `TribulleProtocolV3.as`, `GenderSettings.as`, `TribeModel.as` |
| Test helpers | none (no server, no `support.py`) |
| How it is run | `python3 -m unittest discover -s tests -p test_tribulle_ids.py`; set `TFM_CLIENT=/path/to/tfm-client` if the client lives elsewhere |

```mermaid
flowchart LR
    T[tests/test_tribulle_ids.py] --> O[server/net/opcodes.py Tribulle]
    T --> P[tfm-client/game/src/TribulleProtocolV3.as]
    T --> G[tfm-client/game/src/GenderSettings.as]
    T --> M[tfm-client/game/src/TribeModel.as]
```

## Key ideas

- **Tribulle**: the game's social sub-protocol (friends, whispers, chat channels, marriage, tribes). Every Tribulle message travels inside packet `(60, 3)`; the first 2 bytes of the body are the Tribulle id (e.g. `ADD_FRIEND = 18`, reply `ADD_FRIEND_RESULT = 19`).
- **Incoming vs outgoing (client view)**: in the client, `In...` classes are messages the client receives (the server's replies/notices), `Out...` classes are requests the client sends. The server's constants use plain names (`FRIEND_LIST`, `ADD_FRIEND`).
- **Client tables**: in `TribulleProtocolV3.as`, function `creePaquetEntrant` ("create incoming packet") is a long `if (N == packetId) { inPacket = new InXxx(connection); }` chain; the final `else` branch checks `if (packetId != 133) throw ...` and then creates `InTribeHistoryResult`. For outgoing requests, a `switch` has lines like `case outPacket is OutAddFriend: return 18;`.
- **Swapped names**: after a client update some decompiled `Out...` class names no longer match what they do (for example `GenderSettings.sendGenderChangeRequest` sends `new OutDeleteTribeRank(...)`). For those, the test finds the class by reading the method that sends the request.
- **Regular expression (regex)**: a text pattern. `re.findall` returns every match; groups `( )` capture parts like the number and the class name.
- **`setUpClass`**: runs once before all tests in the class (here: read and parse the big client file once).

## Walkthrough

### Lines 1–5 — imports

```python
import os
import re
import unittest

from server.net.opcodes import Tribulle
```

- `os` for paths and the `TFM_CLIENT` environment variable, `re` for parsing, and the server's `Tribulle` constants.

### Lines 7–15 — where the client source lives

```python
CLIENT_SOURCE = os.path.join(
    os.environ.get('TFM_CLIENT', os.path.join(os.path.dirname(__file__), '..', '..', 'tfm-client')), 'game', 'src'
)
CLIENT_PROTOCOL = os.path.join(
    os.environ.get('TFM_CLIENT', os.path.join(os.path.dirname(__file__), '..', '..', 'tfm-client')),
    'game',
    'src',
    'TribulleProtocolV3.as',
)
```

- Lines 7–9: the client's source folder: `$TFM_CLIENT/game/src`, or by default `<this repo>/../tfm-client/game/src` (`tests/../..` is the folder containing the repo).
- Lines 10–15: the path of the protocol file inside it. (It repeats the same base logic rather than reusing `CLIENT_SOURCE`.)

### Lines 17–85 — server reply constant → client `In` class

```python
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
```

- A mapping from the server's name for a message it sends to the client's class that decodes it. 67 entries; the pattern is mechanical, so here are the ones whose names differ in meaning:

| Server constant | Client class | Why the names differ |
|---|---|---|
| `ADD_IGNORE_RESULT`, `REMOVE_IGNORE_RESULT`, `IGNORE_LIST` | `InAddToBlacklistResult`, `InRemoveFromBlacklistResult`, `InBlacklistResult` | server says "ignore", client says "blacklist" |
| `MARRIED` | `InMarriageCelebrated` | shorter server name |
| `TRIBE_INFO` | `InTribeMemberInfo` | the membership info sent at login |
| `CHANGE_TRIBE_GREETING_RESULT`, `TRIBE_GREETING_CHANGED` | `InChangeTribeMotdResult`, `InTribeMotdChanged` | MOTD = "message of the day" |
| `DESIGNATE_TRIBE_CHIEF_RESULT` | `InTransferLeadershipResult` | "chief" vs "leadership" |
| `TRIBE`, `TRIBE_MEMBER_UPDATED` | `InTribeSettingsChanged`, `InTribeMemberSettingsChanged` | |
| `CHANNEL_JOINED`, `CHANNEL_LEFT` | `InChannelMemberJoined`, `InChannelMemberLeft` | someone else joined/left a channel |
| `TRIBE_HISTORY_RESULT` | `InTribeHistoryResult` | the special last `else` branch (id 133) |

### Lines 86–121 — server request constant → client `Out` class

```python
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
```

- Same idea for requests the server receives. 34 entries. Notable ones:

| Server constant | Client class | Note |
|---|---|---|
| `CHANGE_AVATAR` | `TribulleIntParamRequest` | a generic "one int parameter" request class |
| `ADD_IGNORE` / `REMOVE_IGNORE` / `REQUEST_IGNORE_LIST` | `OutAddToBlacklist` / `OutRemoveFromBlacklist` / `OutRequestBlacklist` | ignore = blacklist |
| `CHANNEL_MEMBERS` | `OutListChannelMembers` | |
| `DESIGNATE_TRIBE_CHIEF` | `OutTransferTribeLeadership` | |

- `CHANGE_GENDER`, `DELETE_TRIBE_RANK` and `TRIBE_HISTORY` are missing on purpose: see `SENT_BY`.

### Lines 122–127 — requests found through the method that sends them

```python
# requests whose decompiled class names got swapped by a client update: found by the method that sends them
SENT_BY = {
    'CHANGE_GENDER': ('GenderSettings', 'sendGenderChangeRequest'),
    'DELETE_TRIBE_RANK': ('TribeModel', 'deleteTribeRank'),
    'TRIBE_HISTORY': ('TribeModel', 'requestTribeHistoryPage'),
}
```

- Line 122: explains why these three cannot be looked up by class name.
- Lines 123–127: constant → (client file without `.as`, method name). The test reads that method and takes whatever `Out...` class it sends. Example from the client: `sendGenderChangeRequest` does `sendForumPacket(new OutDeleteTribeRank(...))`, so the gender request's id is the id of the class named `OutDeleteTribeRank`.

### Lines 130–147 — parse the client tables once

```python
@unittest.skipUnless(os.path.isfile(CLIENT_PROTOCOL), 'tfm-client not found next to tfm-server')
class TribulleIdsTest(unittest.TestCase):
    """Tribulle 2 ids must match the client's TribulleProtocolV3 tables."""

    @classmethod
    def setUpClass(cls):
        with open(CLIENT_PROTOCOL, encoding='utf-8', errors='replace') as f:
            source = f.read()
        incoming = source[source.index('function creePaquetEntrant') : source.index('function traiterPaquetEntrant')]
```

- Line 130: skip the class when the client file is missing (e.g. in Docker builds or CI without the client).
- Line 132: docstring ("Tribulle 2" is the protocol generation; V3 is the client file name).
- Lines 136–137: read the whole file; undecodable bytes become replacement characters instead of failing.
- Line 138: cut out only the body of `creePaquetEntrant` (from its start up to the next function, `traiterPaquetEntrant`), so other `packetId` comparisons in the file do not pollute the result.

```python
        cls.replies = {
            name: int(a or b)
            for a, b, name in re.findall(
                r'(?:(\d+) == packetId|packetId == (\d+))\)\s*\{\s*inPacket = new (\w+)\(', incoming
            )
        }
        last = re.search(r'packetId != (\d+)\)\s*\{[^}]*\}\s*inPacket = new (\w+)\(', incoming)
        cls.replies[last[2]] = int(last[1])
        cls.requests = {name: int(code) for name, code in re.findall(r'outPacket is (\w+):\s*return (\d+);', source)}
```

- Lines 139–144: find every `N == packetId)` or `packetId == N)` followed by `{ inPacket = new ClassName(`. Both orders are accepted because the decompiler writes either. `\s*` also matches the Windows `\r\n` line ends in the file. Exactly one of groups `a`/`b` is set, so `int(a or b)` is the id. Result: `{'InConnectionInfo': 3, ...}`.
- Lines 145–146: the last branch is written differently (`if (packetId != 133) { throw ... } inPacket = new InTribeHistoryResult(`); `[^}]*` skips the throw block. It is added to the same dict. `last[1]`/`last[2]` are the regex groups.
- Line 147: outgoing ids from the whole file: `case outPacket is OutAddFriend: return 18;` → `{'OutAddFriend': 18, ...}`.

### Lines 149–151 — replies match

```python
    def test_replies(self):
        for constant, name in REPLIES.items():
            self.assertEqual(getattr(Tribulle, constant), self.replies[name], constant)
```

- For each pair, the server's number (`getattr(Tribulle, 'FRIEND_LIST')`) must equal the client's number for that class. A missing class raises `KeyError` (the test errors). The constant name is the failure message.

### Lines 153–155 — requests match

```python
    def test_requests(self):
        for constant, name in REQUESTS.items():
            self.assertEqual(getattr(Tribulle, constant), self.requests[name], constant)
```

- Same for request ids.

### Lines 157–162 — swapped requests match via their sender

```python
    def test_requests_found_by_sender(self):
        for constant, (source, method) in SENT_BY.items():
            with open(os.path.join(CLIENT_SOURCE, source + '.as'), encoding='utf-8', errors='replace') as f:
                body = f.read().split(f'function {method}(', 1)[1]
            name = re.search(r'sendForumPacket\(new (\w+)\(', body)[1]
            self.assertEqual(getattr(Tribulle, constant), self.requests[name], constant)
```

- Line 159: open e.g. `GenderSettings.as`.
- Line 160: keep the text after `function sendGenderChangeRequest(`.
- Line 161: the first `sendForumPacket(new SomeClass(` after it gives the class actually sent.
- Line 162: the server constant must equal that class's id from the outgoing table.

### Lines 165–166 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

1. `setUpClass` reads `TribulleProtocolV3.as` once and builds two dicts: client class name → id for replies and for requests.
2. `test_replies` walks `REPLIES`: e.g. `FRIEND_LIST` → `InFriendList` → client id 34; server `Tribulle.FRIEND_LIST` is 34 → pass.
3. `test_requests` walks `REQUESTS` the same way.
4. `test_requests_found_by_sender` opens `GenderSettings.as`, sees the gender method sends `OutDeleteTribeRank`, looks up that class's id (10) and compares with `Tribulle.CHANGE_GENDER` (10).

## Gotchas

- The test is skipped unless the client source exists, so in environments without `tfm-client` it proves nothing; run it locally after updating the client.
- It only checks the constants listed in the three tables. A new `Tribulle` constant is not checked until it is added here.
- The regexes depend on the decompiler's exact output style (`inPacket = new X(`, `case outPacket is X: return N;`). A different decompiler or format change will make the dicts empty and every lookup fail with `KeyError`.
- `test_requests_found_by_sender` takes the first `sendForumPacket(new ...)` after the method header; if the method stops sending a packet, it would pick one from a later method.
