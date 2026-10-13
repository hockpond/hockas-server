"""Shop: catalog (built by tools/build_shop_catalog.py), currencies, owned items, outfit and shaman object skins."""
import json, os

from protocol import Packet

SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
CATALOG_FILE = os.path.join(SERVER_DIR, 'shop_catalog.json')
FUR_BADGES = {int(fur): badge for fur, badge in json.load(open(os.path.join(SERVER_DIR, 'fur_badges.json'))).items()}
BANNER_DIR = os.path.join(SERVER_DIR, '..', 'assets', 'www.transformice.com', 'images', 'x_transformice', 'x_banniere')
BANNERS = sorted(int(f[:-4]) for f in os.listdir(BANNER_DIR) if f[:-4].isdigit()) if os.path.isdir(BANNER_DIR) else []
BANNER_PRICE = (500, 50)
STARTING_CHEESE, STARTING_FRAISE = 5000, 500
CLOTHING_SLOTS = 12   # client: ClothingSlots.ALL_CLOTHING_SLOTS
FUR_CATEGORY = 22     # client: ClothingSlots.furCategoryId
DEFAULT_FUR, DEFAULT_FUR_COLOR = 1, 0x78583A

FROM_CLIENT = {
    (20, 15): 'on_open_shop',
    (20, 19): 'on_buy_clothing',
    (20, 18): 'on_equip_clothing',
    (20, 21): 'on_set_clothing_colors',
    (20, 20): 'on_unlock_clothing_colors',
    (20, 23): 'on_buy_shaman_item',
    (20, 24): 'on_equip_shaman_item',
    (20, 26): 'on_set_shaman_item_colors',
    (149, 33): 'on_buy_banner',
    (149, 32): 'on_equip_banner',
}
SHOP_DATA = (8, 20)
SHOP_ITEM_OWNED = (20, 2)
SHOP_CURRENCY = (20, 15)
SHOP_LOOK = (20, 17)
SHOP_EQUIPPED_SHAMAN_ITEMS = (20, 24)
PRELOAD_FURS = (144, 34)
BADGE_UNLOCKED = (8, 42)
LAST_BUILT_IN_FUR = 217


def clothing_id(category, index):
    """client: ClothingItemDef.computeShopItemId"""
    return category * 10000 + index + 10000 if index > 99 else category * 100 + index


def split_clothing_id(item_id):
    return ((item_id - 10000) // 10000, (item_id - 10000) % 10000) if item_id > 9999 else (item_id // 100, item_id % 100)


def shaman_item_id(base, skin):
    """client: ShamanObjectSkins.composeObjectCode"""
    if skin == 0:
        return base
    return base * 10000 + skin + 10000 if skin > 99 else base * 100 + skin


def load_catalog():
    """{clothing item id: (category, index, colour slots, cheese price, fraise price)}, same for shaman skins."""
    if not os.path.isfile(CATALOG_FILE):
        print(f'no {CATALOG_FILE}: shop is empty (run tools/build_shop_catalog.py)', flush=True)
        return {}, {}
    data = json.load(open(CATALOG_FILE))
    return ({clothing_id(c[0], c[1]): tuple(c) for c in data['clothing']},
            {shaman_item_id(c[0], c[1]): tuple(c) for c in data['shaman']})


CLOTHING_CATALOG, SHAMAN_CATALOG = load_catalog()


class ShopPlayer:
    """Shop state and packet handlers; mixed into Player."""

    def init_shop(self):
        self.cheese_coins, self.strawberries = STARTING_CHEESE, STARTING_FRAISE
        self.fur, self.worn = DEFAULT_FUR, [0] * CLOTHING_SLOTS   # worn[category] = item index, 0 = nothing
        self.owned_clothing = {}      # item id -> custom colours ([] = customisable, default colours) or None
        self.owned_shaman_items = {}  # shaman item id -> colours or None
        self.equipped_shaman_items = set()
        self.owned_banners, self.banner = [], 0

    def shop_items(self):
        return {'fur': self.fur, 'worn': self.worn, 'look': self.look_string(),
                'clothing': list(self.owned_clothing.items()), 'shaman': list(self.owned_shaman_items.items()),
                'equipped_shaman': sorted(self.equipped_shaman_items), 'badges': self.badges(),
                'banners': self.owned_banners, 'banner': self.banner}

    def badges(self):
        furs = (split_clothing_id(item_id) for item_id in self.owned_clothing)
        return sorted(FUR_BADGES[index] for category, index in furs if category == FUR_CATEGORY and index in FUR_BADGES)

    def load_shop_items(self, items):
        self.fur, self.worn = items.get('fur', DEFAULT_FUR), items.get('worn', self.worn)
        self.owned_clothing = {item_id: colors for item_id, colors in items.get('clothing', [])}
        self.owned_shaman_items = {item_id: colors for item_id, colors in items.get('shaman', [])}
        self.equipped_shaman_items = set(items.get('equipped_shaman', []))
        self.owned_banners, self.banner = items.get('banners', []), items.get('banner', 0)

    def send_fur_preload(self):
        furs = [index for category, index, *_ in CLOTHING_CATALOG.values() if category == FUR_CATEGORY and index > LAST_BUILT_IN_FUR]
        p = Packet(PRELOAD_FURS).varint(len(furs))
        for fur in furs:
            p.varint(fur)
        self.send(p)

    def look_string(self):
        """`fur;item0,item1,...` with `_hex+hex` colours after an item (client: MouseLook.setFromLookString)."""
        slots = []
        for category, index in enumerate(self.worn):
            colors = self.owned_clothing.get(clothing_id(category, index)) if index else None
            slots.append(str(index) + ('_' + '+'.join(f'{c:x}' for c in colors) if colors else ''))
        return f'{self.fur};' + ','.join(slots)

    def send_shop(self):
        """Whole shop state (client: InShopData)."""
        p = Packet(SHOP_DATA).int(self.cheese_coins).int(self.strawberries).utf(self.look_string())
        p.varint(len(self.owned_clothing))
        for item_id, colors in self.owned_clothing.items():
            p.varint(item_id).bool(False).varint(-1 if colors is None else len(colors))
            for c in colors or []:
                p.varint(c)
        p.int(len(CLOTHING_CATALOG))
        for category, index, color_slots, cheese, fraise in CLOTHING_CATALOG.values():
            p.short(category).short(index).byte(color_slots).bool(False).byte(0).int(cheese).int(fraise).bool(False)
        p.byte(0)   # ready-made outfits
        p.short(0)  # saved outfits
        p.short(len(self.owned_shaman_items))
        for item_id, colors in self.owned_shaman_items.items():
            p.short(item_id).byte(int(item_id in self.equipped_shaman_items)).byte(0 if colors is None else len(colors) + 1)
            for c in colors or []:
                p.int(c)
        p.short(len(SHAMAN_CATALOG))
        for item_id, (_, _, color_slots, cheese, fraise) in SHAMAN_CATALOG.items():
            p.int(item_id).byte(color_slots).bool(False).byte(0).int(cheese).short(fraise)
        p.varint(0).varint(0)  # emoji catalog, owned emojis
        p.varint(len(BANNERS))
        for banner in BANNERS:
            p.varint(banner).varint(BANNER_PRICE[0]).varint(BANNER_PRICE[1]).bool(False)
        p.varint(len(self.owned_banners))
        for banner in self.owned_banners:
            p.varint(banner)
        p.varint(self.banner)
        self.send(p)

    def send_look(self):
        """Current outfit (client: InShopLookPreview)."""
        p = Packet(SHOP_LOOK).short(self.fur)
        for category, index in enumerate(self.worn):
            colors = (self.owned_clothing.get(clothing_id(category, index)) if index else None) or []
            p.int(index).byte(len(colors))
            for c in colors:
                p.int(c)
        self.send(p.int(DEFAULT_FUR_COLOR))

    def pay(self, use_strawberries, cheese_price, fraise_price):
        if use_strawberries and self.strawberries >= fraise_price:
            self.strawberries -= fraise_price
        elif not use_strawberries and self.cheese_coins >= cheese_price:
            self.cheese_coins -= cheese_price
        else:
            return False
        self.send(Packet(SHOP_CURRENCY).int(self.cheese_coins).int(self.strawberries))
        return True

    def on_open_shop(self, packet):
        self.send_shop()

    def on_buy_clothing(self, packet):
        item_id, use_strawberries = packet.int(), packet.byte() == 1
        item = CLOTHING_CATALOG.get(item_id)
        if item and item_id not in self.owned_clothing and self.pay(use_strawberries, item[3], item[4]):
            # refresh first (it re-shows the item grid but rebuilds the preview mouse), then mark owned:
            # ShopWindow.markItemOwned plays the "holding up the item" animation only for a not-yet-owned item
            self.send_shop()
            self.owned_clothing[item_id] = None
            self.send(Packet(SHOP_ITEM_OWNED).int(item_id).byte(0))
            badge = FUR_BADGES.get(item[1]) if item[0] == FUR_CATEGORY else None
            if badge:
                badge_packet = Packet(BADGE_UNLOCKED).int(self.id).short(badge)
                self.room.broadcast(badge_packet) if self.room else self.send(badge_packet)
            self.send_equipped_shaman_items()  # side effect wanted: ShopWindow.refreshItemGrid, "Buy" -> "Wear"

    def on_equip_clothing(self, packet):
        item_id = packet.int()
        if item_id not in self.owned_clothing:
            return
        category, index = split_clothing_id(item_id)
        if category == FUR_CATEGORY:
            self.fur = DEFAULT_FUR if self.fur == index else index
        elif category < CLOTHING_SLOTS:
            self.worn[category] = 0 if self.worn[category] == index else index
        self.send_look()

    def on_set_clothing_colors(self, packet):
        item_id, count = packet.int(), packet.byte()
        if self.owned_clothing.get(item_id) is not None:
            self.owned_clothing[item_id] = [packet.int() for _ in range(count)]
            self.send_look()

    def on_unlock_clothing_colors(self, packet):
        item_id = packet.int()
        if item_id in self.owned_clothing and self.owned_clothing[item_id] is None:
            self.owned_clothing[item_id] = []  # ponytail: colour customisation is free
            self.send_shop()

    def on_buy_shaman_item(self, packet):
        item_id, use_strawberries = packet.short(), packet.byte() == 1
        item = SHAMAN_CATALOG.get(item_id)
        if item and item_id not in self.owned_shaman_items and self.pay(use_strawberries, item[3], item[4]):
            self.owned_shaman_items[item_id] = None
            self.send_shop()

    def on_equip_shaman_item(self, packet):
        item_id = packet.int()
        if item_id not in self.owned_shaman_items:
            return
        base = SHAMAN_CATALOG[item_id][0]
        if item_id in self.equipped_shaman_items:
            self.equipped_shaman_items.discard(item_id)
        else:  # one skin per shaman object
            self.equipped_shaman_items = {i for i in self.equipped_shaman_items if SHAMAN_CATALOG[i][0] != base} | {item_id}
        self.send_equipped_shaman_items()

    def on_buy_banner(self, packet):
        banner, use_strawberries = packet.varint(), packet.varint() == 1
        if banner in BANNERS and banner not in self.owned_banners and self.pay(use_strawberries, *BANNER_PRICE):
            self.owned_banners.append(banner)
            self.send_shop()

    def on_equip_banner(self, packet):
        banner = packet.varint()
        if banner in self.owned_banners:
            self.banner = 0 if self.banner == banner else banner
            self.send_shop()

    def send_equipped_shaman_items(self):
        p = Packet(SHOP_EQUIPPED_SHAMAN_ITEMS).short(len(self.equipped_shaman_items))
        for i in self.equipped_shaman_items:
            p.short(i)
        self.send(p)

    def on_set_shaman_item_colors(self, packet):
        item_id, count = packet.short(), packet.byte()
        if item_id in self.owned_shaman_items:
            self.owned_shaman_items[item_id] = [packet.int() for _ in range(count)]
            self.send_shop()
