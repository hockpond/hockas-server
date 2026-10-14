import os
import re
import unittest

import support  # noqa: F401  (puts server/ on the path)
from opcodes import Tribulle

CLIENT_PROTOCOL = os.path.join(os.environ.get('TFM_CLIENT', os.path.join(os.path.dirname(__file__), '..', '..',
                                                                         'tfm-client')),
                               'game', 'src', 'LegacyTribulleProtocol.as')

REPLIES = {
    'CHANNEL_MESSAGE_RESULT': 'ResultatMessageCanal', 'CHANNEL_MESSAGE': 'SignaleMessageCanal',
    'JOIN_CHANNEL_RESULT': 'ResultatRejoindreCanal', 'LEAVE_CHANNEL_RESULT': 'ResultatQuitterCanal',
    'CHANNEL_JOINED': 'SignaleRejointCanal', 'CHANNEL_LEFT': 'SignaleQuitteCanal',
    'CHANNEL_MEMBER_JOINED': 'SignaleMembreRejointCanal', 'CHANNEL_MEMBER_LEFT': 'SignaleMembreQuitteCanal',
    'WHISPER_RESULT': 'ResultatMessagePrive', 'SYSTEM_WHISPER': 'RecoitMessagePriveSysteme',
    'WHISPER': 'RecoitMessagePrive', 'SILENCE_RESULT': 'ResultatDefinitModeSilence',
    'CHANNEL_MEMBERS_RESULT': 'ResultatDemandeMembresCanal', 'ADD_FRIEND_RESULT': 'ResultatAjoutAmi',
    'REMOVE_FRIEND_RESULT': 'ResultatRetireAmi', 'FRIEND_LIST_RESULT': 'ResultatListeAmis',
    'FRIEND_ADDED': 'SignaleAjoutAmi', 'FRIEND_LOCATION': 'SignaleModificationLocalisationAmi',
    'FRIEND_REMOVED': 'SignaleRetraitAmi', 'FRIEND_CONNECTED': 'SignaleConnexionAmi',
    'FRIEND_DISCONNECTED': 'SignaleDeconnexionAmi', 'FRIEND_NOW_MUTUAL': 'SignaleAjoutAmiBidirectionnel',
    'FRIEND_NO_LONGER_MUTUAL': 'SignaleRetraitAmiBidirectionnel', 'ADD_IGNORE_RESULT': 'ResultatAjoutListeNoire',
    'REMOVE_IGNORE_RESULT': 'ResultatRetireListeNoire', 'IGNORE_LIST_RESULT': 'ResultatListeNoire',
    'IGNORE_ADDED': 'SignaleAjoutListeNoire', 'IGNORE_REMOVED': 'SignaleRetraitListeNoire',
    'CHANGE_GENDER_RESULT': 'ResultatChangerDeGenre', 'GENDER_CHANGED': 'SignaleChangementDeGenre',
}
REQUESTS = {
    'SEND_CHANNEL_MESSAGE': 'EnvoitMessageCanal', 'JOIN_CHANNEL': 'RejoindreCanal', 'LEAVE_CHANNEL': 'QuitterCanal',
    'SEND_WHISPER': 'EnvoitMessagePrive', 'SET_SILENCE': 'DefinitModeSilence', 'CHANNEL_MEMBERS': 'DemandeMembresCanal',
    'ADD_FRIEND': 'AjoutAmi', 'REMOVE_FRIEND': 'RetireAmi', 'FRIEND_LIST': 'ListeAmis', 'ADD_IGNORE': 'AjoutListeNoire',
    'REMOVE_IGNORE': 'RetireListeNoire', 'IGNORE_LIST': 'ListeNoire', 'CHANGE_GENDER': 'ChangerDeGenre',
}


@unittest.skipUnless(os.path.isfile(CLIENT_PROTOCOL), 'tfm-client not found next to tfm-server')
class TribulleIdsTest(unittest.TestCase):
    """The client reads replies by the ids in creePaquetEntrant and sends requests with getIdPaquet."""

    @classmethod
    def setUpClass(cls):
        with open(CLIENT_PROTOCOL, encoding='utf-8', errors='replace') as f:
            source = f.read()
        incoming = source[source.index('function creePaquetEntrant'):source.index('function traiterPaquetEntrant')]
        cls.replies = {name: int(a or b) for a, b, name in
                       re.findall(r'(?:(\d+) == packetId|packetId == (\d+))\)\s*\{\s*incomingPacket = new V_ET_(\w+)\(',
                                  incoming)}
        cls.requests = {name: int(code) for name, code in
                        re.findall(r'outgoingPacket is V_ST_(\w+):\s*return (\d+);', source)}

    def test_replies(self):
        for constant, name in REPLIES.items():
            self.assertEqual(getattr(Tribulle, constant), self.replies[name], constant)

    def test_requests(self):
        for constant, name in REQUESTS.items():
            self.assertEqual(getattr(Tribulle, constant), self.requests[name], constant)


if __name__ == '__main__':
    unittest.main()
