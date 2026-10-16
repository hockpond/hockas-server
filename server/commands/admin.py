"""Admin commands: server shutdown, round time, respawn, roles, currency and consumables."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Optional

from server.accounts.roles import Role, parse_role
from server.commands.registry import command
from server.commands.room import player_in_room
from server.consumables.items import CATALOG
from server.consumables.items import give as give_consumable
from server.game.messages import send_message
from server.net.opcodes import Outgoing
from server.net.protocol import Packet
from server.net.security import audit
from server.shop.catalog import CODE_REWARDS
from server.shop.gift_codes import MAX_PER_BATCH, show

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World

ADMIN = (Role.ADMIN,)
WARNING_SECONDS = (600, 300, 120, 60, 30, 10)
MAX_ROUND_SECONDS = 32767
CURRENCY_IDS = {'cheese': 0, 'fraises': 1}


def parse_delay(text: str) -> Optional[int]:
    text = text.strip().lower() or '1'
    in_seconds = text.endswith('s')
    number = text[:-1] if in_seconds else text
    if not number.isdigit():
        return None
    return int(number) if in_seconds else int(number) * 60


def warn_players(world: World, seconds_left: int) -> None:
    for player in world.players():
        player.send(Packet(Outgoing.SERVER_SHUTDOWN).int(seconds_left * 1000))


async def shut_down(world: World, seconds: int) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    warn_players(world, seconds)
    for seconds_left in WARNING_SECONDS:
        if seconds_left < seconds:
            await asyncio.sleep(max(0.0, deadline - seconds_left - loop.time()))
            warn_players(world, seconds_left)
    await asyncio.sleep(max(0.0, deadline - loop.time()))
    for player in list(world.players()):
        player.writer.close()
    world.stopped.set()


def cancel_shutdown(world: World) -> bool:
    if not world.shutdown_task or world.shutdown_task.done():
        return False
    world.shutdown_task.cancel()
    return True


@command('shutdown', 'reboot', roles=ADMIN)
def shutdown(player: Player, argument: str) -> None:
    world = player.world
    if argument.strip() == 'off':
        if cancel_shutdown(world):
            send_message(player, '<J>Shutdown cancelled.')
        return
    seconds = parse_delay(argument)
    if seconds is None:
        return send_message(player, '<R>/shutdown [minutes | <seconds>s | off]')
    cancel_shutdown(world)
    world.shutdown_task = asyncio.create_task(shut_down(world, seconds))


@command('setroundtime', 'settime', roles=ADMIN)
def set_round_time(player: Player, argument: str) -> None:
    if not player.room:
        return
    if not argument.isdigit() or not 0 < int(argument) <= MAX_ROUND_SECONDS:
        return send_message(player, '<R>/setroundtime <seconds>')
    player.room.set_round_time(int(argument))
    send_message(player, f'<J>Round time set to <BL>{argument}</BL> seconds.')


@command('respawn', roles=ADMIN)
def respawn(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    target = player_in_room(room, argument) if argument else player
    if not target:
        return send_message(player, f'<R>{argument} is not in this room.')
    target.is_dead = target.has_finished = target.has_cheese = False
    room.respawn(target)
    send_message(player, f'<V>{target.name}</V> <J>respawned.')


@command('setrole', 'setroles', roles=ADMIN)
def set_roles(player: Player, argument: str) -> None:
    words = argument.split()
    if not words:
        return send_message(
            player, '<R>/setrole <name> [roles...]  (' + ', '.join(role.name.lower() for role in Role) + ')'
        )
    account = player.world.accounts.get(words[0])
    if not account:
        return send_message(player, f'<R>No account named {words[0]}.')
    try:
        roles = sorted({parse_role(word) for word in words[1:]})
    except KeyError as error:
        return send_message(player, f'<R>Unknown role {error.args[0].lower()}.')
    role_names = [role.name.lower() for role in roles]
    player.world.accounts.set_roles(account.name, [int(role) for role in roles])
    audit('roles_changed', account=account.name, by=player.name, roles=role_names)
    target = player.world.find_player(account.name)
    if target:
        target.roles = [int(role) for role in roles]
    send_message(
        player,
        f'<V>{account.name}</V> <J>roles: <BL>{", ".join(role_names) or "none"}</BL>.'
        + (' They must log in again for the client to show it.' if target else ''),
    )


def give_currency(player: Player, argument: str, currency: str) -> None:
    words = argument.split()
    if len(words) != 2 or not words[1].lstrip('-').isdigit():
        return send_message(player, f'<R>/give{currency} <name> <amount>')
    amount = int(words[1])
    target = player.world.find_player(words[0])
    if target and not target.is_guest:
        inventory = target.inventory
        if currency == 'cheese':
            inventory.cheese = max(0, inventory.cheese + amount)
            total = inventory.cheese
        else:
            inventory.strawberries = max(0, inventory.strawberries + amount)
            total = inventory.strawberries
        target.save_inventory()
        if amount > 0:
            target.send(Packet(Outgoing.CURRENCY_RECEIVED).byte(CURRENCY_IDS[currency]).int(amount))
        name = target.name
    else:
        account = player.world.accounts.get(words[0])
        if not account:
            return send_message(player, f'<R>No account named {words[0]}.')
        total = player.world.accounts.add_shop_currency(account.name, currency == 'cheese', amount)
        name = account.name
    send_message(player, f'<V>{name}</V> <J>now has <BL>{total}</BL> {currency}.')


@command('gencode', 'gencodes', roles=ADMIN)
def generate_gift_codes(player: Player, argument: str) -> None:
    words = argument.lower().split()
    count = int(words[0]) if words and words[0].isdigit() else 1
    reward = words[-1] if words and not words[-1].isdigit() else 'japan_expo'
    if not 0 < count <= MAX_PER_BATCH or reward not in CODE_REWARDS or len(words) > 2:
        return send_message(player, f'<R>/gencode [1-{MAX_PER_BATCH}] [{" | ".join(CODE_REWARDS)}]')
    codes = player.world.gift_codes.generate(reward, count, player.name)
    audit('gift_codes_generated', by=player.name, reward=reward, count=count)
    send_message(player, f'<J>{count} {reward} code(s), single use, type them in /code:')
    for code in codes:
        send_message(player, f'<V>{show(code)}')


@command('givecheese', roles=ADMIN)
def give_cheese(player: Player, argument: str) -> None:
    give_currency(player, argument, 'cheese')


@command('givefraises', 'givestrawberries', roles=ADMIN)
def give_fraises(player: Player, argument: str) -> None:
    give_currency(player, argument, 'fraises')


@command('giveitem', 'giveitems', roles=ADMIN)
def give_item(player: Player, argument: str) -> None:
    words = argument.split()
    valid_item = len(words) >= 2 and (words[1].isdigit() or words[1].lower() == 'all')
    valid_amount = len(words) == 2 or (len(words) == 3 and words[2].lstrip('-').isdigit())
    if not (valid_item and valid_amount):
        return send_message(player, '<R>/giveitem <player> <item id | all> [amount]')
    target = player.world.find_player(words[0])
    if not target or target.is_guest:
        return send_message(player, f'<R>{words[0]} is not online.')
    item_ids = sorted(CATALOG) if words[1].lower() == 'all' else [int(words[1])]
    if item_ids[0] not in CATALOG:
        return send_message(player, f'<R>Unknown item {words[1]}.')
    amount = int(words[2]) if len(words) == 3 else 1
    for item_id in item_ids:
        give_consumable(target, item_id, amount)
    what = f'{len(item_ids)} items' if len(item_ids) > 1 else CATALOG[item_ids[0]].name
    send_message(player, f'<V>{target.name}</V> <J>got <BL>{amount}</BL> x {what}.')
