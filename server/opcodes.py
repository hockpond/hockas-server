class Incoming:
    HANDSHAKE = (28, 1)
    LANGUAGE = (176, 1)
    CLIENT_ERROR = (28, 4)
    LOGIN = (26, 8)
    CREATE_ACCOUNT = (26, 7)
    REQUEST_CAPTCHA = (26, 20)

    MOVEMENT = (149, 26)
    DIED = (4, 5)
    GOT_CHEESE = (5, 19)
    ENTERED_HOLE = (5, 18)
    SHAMAN_SUMMON = (5, 20)
    CHAT = (6, 6)
    COMMAND = (6, 26)
    JOIN_ROOM = (5, 38)
    EMOTE = (8, 1)
    CROUCH = (4, 9)

    UPGRADE_SKILL = (8, 21)
    RESET_SKILLS = (8, 22)

    OPEN_SHOP = (20, 15)
    BUY_CLOTHING = (20, 19)
    EQUIP_CLOTHING = (20, 18)
    SET_CLOTHING_COLORS = (20, 21)
    UNLOCK_CLOTHING_COLORS = (20, 20)
    BUY_SHAMAN_ITEM = (20, 23)
    EQUIP_SHAMAN_ITEM = (20, 24)
    SET_SHAMAN_ITEM_COLORS = (20, 26)
    BUY_BANNER = (149, 33)
    EQUIP_BANNER = (149, 32)

    TRIBULLE = (60, 1)            # short tribulle code + body (client: OutTribulleLegacyPacket)

    UNLOGGED = frozenset({(26, 26), MOVEMENT, (8, 30), (26, 13), (100, 2), LOGIN, CREATE_ACCOUNT})


class Outgoing:
    LEGACY = (1, 1)

    HANDSHAKE_OK = (26, 3)
    LANGUAGE_OK = (176, 5)
    LOGIN_OK = (26, 2)
    LOGIN_RESULT = (26, 12)
    CAPTCHA = (26, 20)

    JOINED_ROOM = (5, 21)
    NEW_MAP = (5, 2)
    PLAYER_LIST = (144, 1)
    PLAYER_JOINED = (144, 2)
    SHAMAN_INFO = (8, 11)
    ROUND_TIME = (5, 22)
    START_ROUND = (5, 10)

    PLAYER_MOVEMENT = (144, 48)
    PLAYER_GOT_CHEESE = (144, 6)
    PLAYER_FINISHED = (8, 6)
    SHAMAN_SUMMON = (5, 20)
    CHAT_MESSAGE = (6, 6)
    PLAYER_EMOTE = (8, 1)
    PLAYER_CROUCH = (4, 9)

    PROFILE = (8, 16)
    CURRENCY_GAIN = (8, 2)
    LEVEL = (8, 8)
    XP_GAIN = (8, 9)
    SKILLS = (8, 22)
    TITLE_CHANGED = (100, 72)
    BADGE_UNLOCKED = (8, 42)
    UNLOCKED_EMOJIS = (144, 44)
    PRELOAD_FURS = (144, 34)

    SHOP_DATA = (8, 20)
    SHOP_ITEM_OWNED = (20, 2)
    SHOP_CURRENCY = (20, 15)
    SHOP_LOOK = (20, 17)
    SHOP_EQUIPPED_SHAMAN_ITEMS = (20, 24)

    LEGACY_PLAYER_DIED = (8, 5)
    LEGACY_PLAYER_LEFT = (8, 7)
    LEGACY_TITLE_UNLOCKED = (8, 14)

    TRIBULLE = (60, 1)            # short tribulle code + body (client: PacketHandler 60,1 -> LegacyTribulleProtocol)


class Tribulle:
    """Codes inside packet 60,1 (client: LegacyTribulleProtocol)."""
    CHANGE_GENDER = 157           # in: int sequence, int gender
    CHANGE_GENDER_RESULT = 158    # out: int sequence, byte result
    GENDER_CHANGED = 159          # out: utf name, int gender
    USER_GAME_INFO = 166          # out: int sequence, int id, int avatar, int gender, int spouse id, utf spouse

    SUCCESS = 0                   # V_NT_ErreurTribulle.SUCCES
    INVALID_ID = 10               # V_NT_ErreurTribulle.ID_INVALIDE


class LoginResult:
    ALREADY_CONNECTED = 1
    WRONG_LOGIN = 2
    NAME_TAKEN = 3
    BAD_NAME = 4
    WRONG_CAPTCHA = 7
    EMAIL_TAKEN = 10
