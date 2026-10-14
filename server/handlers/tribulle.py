"""Tribulle (community) messages carried in packet 60,1. Only gender is implemented."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from dispatch import handles
from opcodes import Incoming, Outgoing, Tribulle
from protocol import Packet, PacketReader

if TYPE_CHECKING:
    from player import Player

log = logging.getLogger(__name__)

GENDERS = (0, 1, 2)  # unknown, female, male (client: UtilTribulle.GENRE_INCONNU / GENRE_FILLE / GENRE_GARCON)


def tribulle_packet(code: int) -> Packet:
    return Packet(Outgoing.TRIBULLE).short(code)


def send_user_game_info(player: Player, sequence: int = 0) -> None:
    """Sets the client's own gender (client: GestionnaireDonneesUtilisateurVieux.onReponseDemandeInfosJeuUtilisateur).

    Sent at login and after a change: the GENDER_CHANGED signal alone doesn't update the local player, because
    it is matched against Constantes.LOGIN, which the client never sets.
    """
    player.send(tribulle_packet(Tribulle.USER_GAME_INFO).int(sequence).int(player.id).int(0).int(player.gender)
                .int(0).utf(''))


def change_gender(player: Player, sequence: int, gender: int) -> None:
    if gender not in GENDERS:
        player.send(tribulle_packet(Tribulle.CHANGE_GENDER_RESULT).int(sequence).byte(Tribulle.INVALID_ID))
        return
    player.gender = gender
    if not player.is_guest:
        player.world.accounts.set_gender(player.name, gender)
    player.send(tribulle_packet(Tribulle.CHANGE_GENDER_RESULT).int(sequence).byte(Tribulle.SUCCESS))
    player.send(tribulle_packet(Tribulle.GENDER_CHANGED).utf(player.name).int(gender))
    send_user_game_info(player)


@handles(Incoming.TRIBULLE)
def on_tribulle(player: Player, packet: PacketReader) -> None:
    code = packet.short()
    if code == Tribulle.CHANGE_GENDER:
        sequence = packet.int()
        change_gender(player, sequence, packet.int())
    else:
        log.info('   unhandled tribulle code %d', code)
