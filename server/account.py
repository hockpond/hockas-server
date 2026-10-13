import hashlib, hmac, json, os, random, re, sqlite3, struct, time, zlib

from protocol import Packet
from shop import STARTING_CHEESE, STARTING_FRAISE

DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'accounts.db')
NAME_RE = re.compile(r'[A-Za-z][A-Za-z0-9]*(_[A-Za-z0-9]+){0,3}')
PBKDF2_ROUNDS = 200_000
COLUMN_DEFAULTS = {'cheese': 0, 'firsts': 0, 'shop_cheese': STARTING_CHEESE, 'shop_fraise': STARTING_FRAISE,
                   'shop_items': "'{}'", 'xp': 0, 'title': 0, 'skills': "'{}'"}

FROM_CLIENT = {
    (26, 20): 'on_request_captcha',
    (26, 7): 'on_create_account',
}
CAPTCHA = (26, 20)
LOGIN_RESULT = (26, 12)
ALREADY_CONNECTED, WRONG_LOGIN, NAME_TAKEN, BAD_NAME, WRONG_CAPTCHA, EMAIL_TAKEN = 1, 2, 3, 4, 7, 10

CAPTCHA_LETTERS, CAPTCHA_SCALE = 4, 3
FONT = {
    'A': (14, 17, 17, 31, 17, 17, 17), 'B': (30, 17, 17, 30, 17, 17, 30), 'C': (14, 17, 16, 16, 16, 17, 14),
    'D': (30, 17, 17, 17, 17, 17, 30), 'E': (31, 16, 16, 30, 16, 16, 31), 'F': (31, 16, 16, 30, 16, 16, 16),
    'G': (14, 17, 16, 23, 17, 17, 15), 'H': (17, 17, 17, 31, 17, 17, 17), 'J': (7, 2, 2, 2, 2, 18, 12),
    'K': (17, 18, 20, 24, 20, 18, 17), 'L': (16, 16, 16, 16, 16, 16, 31), 'M': (17, 27, 21, 21, 17, 17, 17),
    'N': (17, 17, 25, 21, 19, 17, 17), 'P': (30, 17, 17, 30, 16, 16, 16), 'R': (30, 17, 17, 30, 20, 18, 17),
    'S': (15, 16, 16, 14, 1, 1, 30), 'T': (31, 4, 4, 4, 4, 4, 4), 'U': (17, 17, 17, 17, 17, 17, 14),
    'V': (17, 17, 17, 17, 17, 10, 4), 'W': (17, 17, 17, 21, 21, 21, 10), 'X': (17, 17, 10, 4, 10, 17, 17),
    'Y': (17, 17, 10, 4, 4, 4, 4), 'Z': (31, 1, 2, 4, 8, 16, 31),
}


def db():
    conn = sqlite3.connect(DB_FILE)
    conn.execute('CREATE TABLE IF NOT EXISTS accounts (name TEXT PRIMARY KEY COLLATE NOCASE,'
                  ' email TEXT UNIQUE COLLATE NOCASE, salt BLOB, password BLOB, created INTEGER)')
    columns = {row[1] for row in conn.execute('PRAGMA table_info(accounts)')}
    if 'created' not in columns:
        conn.execute('ALTER TABLE accounts ADD COLUMN created INTEGER')
        conn.execute("UPDATE accounts SET created = strftime('%s', 'now')")
    for column in COLUMN_DEFAULTS.keys() - columns:
        conn.execute(f'ALTER TABLE accounts ADD COLUMN {column} NOT NULL DEFAULT {COLUMN_DEFAULTS[column]}')
    return conn


def stretch(client_hash, salt):
    # client hash (PasswordHasher) is password-equivalent, never store it as is
    return hashlib.pbkdf2_hmac('sha256', client_hash.encode(), salt, PBKDF2_ROUNDS)


def create(name, email, client_hash):
    salt = os.urandom(16)
    with db() as conn:
        if conn.execute('SELECT 1 FROM accounts WHERE name = ?', (name,)).fetchone():
            return NAME_TAKEN
        if email and conn.execute('SELECT 1 FROM accounts WHERE email = ?', (email,)).fetchone():
            return EMAIL_TAKEN
        conn.execute('INSERT INTO accounts (name, email, salt, password, created) VALUES (?, ?, ?, ?, ?)',
                     (name, email or None, salt, stretch(client_hash, salt), int(time.time())))


def check(login, client_hash):
    with db() as conn:
        row = conn.execute('SELECT name, salt, password FROM accounts WHERE name = ? OR email = ?', (login, login)).fetchone()
    if row and hmac.compare_digest(stretch(client_hash, row[1]), row[2]):
        return row[0]


def profile(name):
    with db() as conn:
        row = conn.execute('SELECT name, created, cheese, firsts, xp, title, shop_items FROM accounts WHERE name = ?',
                           (name,)).fetchone()
    return row and (*row[:6], json.loads(row[6]).get('look'))


def add_stats(name, cheese, firsts, xp):
    with db() as conn:
        conn.execute('UPDATE accounts SET cheese = cheese + ?, firsts = firsts + ?, xp = xp + ? WHERE name = ?',
                     (cheese, firsts, xp, name))
        return conn.execute('SELECT cheese, firsts, xp FROM accounts WHERE name = ?', (name,)).fetchone()


def load_skills(name):
    with db() as conn:
        return {int(k): v for k, v in json.loads(conn.execute('SELECT skills FROM accounts WHERE name = ?', (name,)).fetchone()[0]).items()}


def save_skills(name, skills):
    with db() as conn:
        conn.execute('UPDATE accounts SET skills = ? WHERE name = ?', (json.dumps(skills), name))


def set_title(name, title):
    with db() as conn:
        conn.execute('UPDATE accounts SET title = ? WHERE name = ?', (title, name))


def load_shop(name):
    with db() as conn:
        cheese, fraise, items = conn.execute('SELECT shop_cheese, shop_fraise, shop_items FROM accounts WHERE name = ?',
                                             (name,)).fetchone()
    return cheese, fraise, json.loads(items)


def save_shop(name, cheese, fraise, items):
    with db() as conn:
        conn.execute('UPDATE accounts SET shop_cheese = ?, shop_fraise = ?, shop_items = ? WHERE name = ?',
                     (cheese, fraise, json.dumps(items), name))


def normalize_name(name):
    return name[:1].upper() + name[1:].lower()


def valid_name(name):
    return 3 <= len(name) <= 12 and NAME_RE.fullmatch(name) is not None


def captcha_packet(text):
    cells_w, cells_h = CAPTCHA_LETTERS * 6 + 3, 11
    ink = set()
    for i, letter in enumerate(text):
        dy = random.randint(1, 3)
        for y, row in enumerate(FONT[letter]):
            ink |= {(2 + i * 6 + x, dy + y) for x in range(5) if row >> (4 - x) & 1}
    w, h = cells_w * CAPTCHA_SCALE, cells_h * CAPTCHA_SCALE
    pixels = [0xFF000000 if (x // CAPTCHA_SCALE, y // CAPTCHA_SCALE) in ink else 0xFFFFFFFF
              for y in range(h) for x in range(w)]
    body = zlib.compress(b'\x00' + struct.pack('>HHH', w, h, len(pixels)) + struct.pack(f'>{len(pixels)}I', *pixels))
    return Packet(CAPTCHA).int(len(body)).raw(body)


class AccountPlayer:
    captcha = None

    def send_login_result(self, code, info=''):
        self.send(Packet(LOGIN_RESULT).byte(code).utf(info).utf(''))

    def on_request_captcha(self, packet):
        self.captcha = ''.join(random.choices(list(FONT), k=CAPTCHA_LETTERS))
        self.send(captcha_packet(self.captcha))

    def on_create_account(self, packet):
        if self.room:
            return
        name, client_hash, email, captcha = normalize_name(packet.utf().strip()), packet.utf(), packet.utf().strip(), packet.utf()
        expected, self.captcha = self.captcha, None  # one guess per image
        if not expected or captcha.upper() != expected:
            self.send_login_result(WRONG_CAPTCHA)
            return self.on_request_captcha(packet)
        if not valid_name(name):
            self.send_login_result(BAD_NAME)
        elif not client_hash:
            self.send_login_result(WRONG_LOGIN)
        elif error := create(name, email[:100], client_hash):
            self.send_login_result(error, name)
        else:
            print(f'   account created: {name}', flush=True)
            self.finish_login(name, registered=True, room='1')
