"""
Telegram-магазин на основе python-telegram-bot + SQLite

Файл: TG_MARKET_BY_MORGANBLANT.py

Требования:
- Python 3.8+
- python-telegram-bot >= 20.0

Запуск:
- Установите переменную окружения BOT_TOKEN или замените BOT_TOKEN в коде
- python telegram_ptb_store_bot.py
"""

import os
import logging
import sqlite3
from contextlib import closing
from typing import List, Optional
import random
import asyncio
from datetime import datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ---------------------- Конфигурация ----------------------
BOT_TOKEN = os.getenv('BOT_TOKEN', 'ВАШ ТОКЕН')
# Тестовые админские ID (замените на реальные)
ADMIN_IDS = [ВАШ ID, ID ВТОРОГО АДМИНА]

# Стартовые реквизиты — Нужно  редактировать через админ-панель
PAYMENT_DETAILS_DEFAULT = (
    "Реквизиты для пополнения:\n"
    "Сбербанк: 4276 1234 5678 9010\n"
    "ИНН: 1234567890\n"
    "Владелец: Иванова И.И.\n"
    "Комментарий: укажите ваш Telegram ID для зачисления"
)

# Дефолтный юзернейм поддержки (без @). Можно изменить через админку или в БД.
SUPPORT_USERNAME_DEFAULT = 'support_username'

# Файл БД
DB_PATH = 'ptb_store.db'

# Параметры нумерации
ORDER_OFFSET = 6836       # для нумерации заказов
REQUEST_OFFSET = 11746    # для нумерации заявок
FEE = 168                 # комиссия в рублях

# Логирование
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ---------------------- SQL для инициализации ----------------------
CREATE_TABLES = [
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        balance INTEGER DEFAULT 0,
        city_id INTEGER,
        district_id INTEGER
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS admins (
        user_id INTEGER PRIMARY KEY
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS cities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS districts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        city_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        FOREIGN KEY(city_id) REFERENCES cities(id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        district_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        description TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS product_weights (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL,
        weight TEXT NOT NULL,
        price INTEGER NOT NULL,
        FOREIGN KEY(product_id) REFERENCES products(id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS reviews (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        text TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        product_weight_id INTEGER NOT NULL,
        amount INTEGER NOT NULL,
        status TEXT NOT NULL,
        comment TEXT,
        created_at TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """,
]

# ---------------------- Работа с БД ----------------------


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_column(cur: sqlite3.Cursor, table: str, column: str, col_def: str):
    """Проверяет наличие колонки в таблице и добавляет её, если отсутствует.
    col_def — строка вроде "INTEGER DEFAULT 0" или "TEXT" (включая NULL/NOT NULL/DEFAULT если нужно)
    """
    cur.execute(f"PRAGMA table_info({table})")
    cols = [r['name'] for r in cur.fetchall()]
    if column not in cols:
        logger.info(f"Добавляем колонку {column} в таблицу {table}")
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


def migrate_db(conn: sqlite3.Connection):
    """Миграции для интеграции новых функций в уже существующую БД.
    Добавляет отсутствующие колонки и гарантирует существование ключевых настроек.
    """
    cur = conn.cursor()
    # users: возможные новые колонки
    ensure_column(cur, 'users', 'balance', 'INTEGER DEFAULT 0')
    ensure_column(cur, 'users', 'city_id', 'INTEGER')
    ensure_column(cur, 'users', 'district_id', 'INTEGER')

    # product_weights: price может быть добавлен позже
    ensure_column(cur, 'product_weights', 'price', 'INTEGER DEFAULT 0')

    # payments: comment, created_at, status
    ensure_column(cur, 'payments', 'comment', 'TEXT')
    ensure_column(cur, 'payments', 'created_at', 'TEXT')
    ensure_column(cur, 'payments', 'status', 'TEXT DEFAULT "created"')

    # settings: гарантируем ключ payment_details
    cur.execute("SELECT value FROM settings WHERE key = ?", ("payment_details",))
    if cur.fetchone() is None:
        cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("payment_details", PAYMENT_DETAILS_DEFAULT))

    # settings: гарантируем ключ support_username
    cur.execute("SELECT value FROM settings WHERE key = ?", ("support_username",))
    if cur.fetchone() is None:
        cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("support_username", SUPPORT_USERNAME_DEFAULT))

    conn.commit()


def init_db():
    """
    Инициализация базы: создание таблиц и заполнение начальными данными
    (города, районы, тестовые товары/веса, реквизиты, админы).
    Для уже существующих БД выполняются миграции, добавляющие отсутствующие колонки.
    """
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        for sql in CREATE_TABLES:
            cur.execute(sql)
        conn.commit()

        # миграции (добавление колонок и ключей)
        migrate_db(conn)

        # если нет городов — добавить Крымские города + районы + тестовые товары/веса
        cur.execute("SELECT COUNT(*) as c FROM cities")
        if cur.fetchone()['c'] == 0:
            cities = ["Севастополь", "Симферополь", "Ялта", "Алушта", "Джанкой"]
            for city in cities:
                cur.execute("INSERT INTO cities (name) VALUES (?)", (city,))
            conn.commit()

            cur.execute("SELECT id, name FROM cities")
            city_map = {r['name']: r['id'] for r in cur.fetchall()}

            districts = {
                'Севастополь': ['Ленинский район', 'Гагаринский район', 'Нахимовский район', 'Балаклавский район'],
                'Симферополь': ['Киевский район', 'Железнодорожный район', 'Киевский микрорайон', 'Медведевка'],
                'Ялта': ['Виноградное', 'Гаспра', 'Алупка', 'Массандра'],
                'Алушта': ['Алуштинский городской округ', 'Верхняя Кутузовка', 'Нижняя Кутузовка', 'Приморский'],
                'Джанкой': ['Центральный район', 'Пригородный район', 'Северный район', 'Южный район']
            }
            for city, dlist in districts.items():
                city_id = city_map[city]
                for d in dlist:
                    cur.execute("INSERT INTO districts (city_id, name) VALUES (?, ?)", (city_id, d))
            conn.commit()

            # Добавим тестовые товары и веса
            cur.execute("SELECT id FROM districts")
            district_ids = [r['id'] for r in cur.fetchall()]
            for did in district_ids:
                for i in range(1, 5):
                    pname = f"Тест {i}"
                    cur.execute("INSERT INTO products (district_id, name, description) VALUES (?, ?, ?)",
                                (did, pname, f"Описание {pname}"))
                    pid = cur.lastrowid
                    cur.execute("INSERT INTO product_weights (product_id, weight, price) VALUES (?, ?, ?)", (pid, '0.5г', 0))
                    cur.execute("INSERT INTO product_weights (product_id, weight, price) VALUES (?, ?, ?)", (pid, '1г', 0))
                    cur.execute("INSERT INTO product_weights (product_id, weight, price) VALUES (?, ?, ?)", (pid, '1.5г', 0))
            conn.commit()

        # Добавим админов
        for aid in ADMIN_IDS:
            cur.execute("INSERT OR IGNORE INTO admins (user_id) VALUES (?)", (aid,))
        conn.commit()


# ---------------------- Утилиты для работы с данными ----------------------


def ensure_user(user_id: int):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        conn.commit()


def get_balance(user_id: int) -> int:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
        r = cur.fetchone()
        return int(r['balance']) if r else 0


def add_balance(user_id: int, amount: int):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("INSERT OR IGNORE INTO users (user_id, balance) VALUES (?, 0)", (user_id,))
        cur.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id))
        conn.commit()


def deduct_balance(user_id: int, amount: int) -> bool:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
        r = cur.fetchone()
        if not r or r['balance'] < amount:
            return False
        cur.execute("UPDATE users SET balance = balance - ? WHERE user_id = ?", (amount, user_id))
        conn.commit()
        return True


def get_payment_details() -> str:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT value FROM settings WHERE key = ?", ("payment_details",))
        r = cur.fetchone()
        return r['value'] if r else PAYMENT_DETAILS_DEFAULT


def set_payment_details(text: str):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("payment_details", text))
        conn.commit()


# Настройки поддержки (username)
def get_support_username() -> str:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT value FROM settings WHERE key = ?", ("support_username",))
        r = cur.fetchone()
        if not r:
            return SUPPORT_USERNAME_DEFAULT
        # хранить без @
        return (r['value'] or '').lstrip('@')


def set_support_username(text: str):
    username = text.strip().lstrip('@')
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", ("support_username", username))
        conn.commit()


# --- CRUD и чтение каталога ---


def get_cities() -> List[sqlite3.Row]:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, name FROM cities ORDER BY name")
        return cur.fetchall()


def get_districts_by_city(city_id: int) -> List[sqlite3.Row]:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, name FROM districts WHERE city_id = ? ORDER BY name", (city_id,))
        return cur.fetchall()


def get_products_by_district(district_id: int) -> List[sqlite3.Row]:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, name, description FROM products WHERE district_id = ? ORDER BY name", (district_id,))
        return cur.fetchall()


def get_weights_by_product(product_id: int) -> List[sqlite3.Row]:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, weight, price FROM product_weights WHERE product_id = ? ORDER BY id", (product_id,))
        return cur.fetchall()


def get_product(product_id: int) -> Optional[sqlite3.Row]:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM products WHERE id = ?", (product_id,))
        return cur.fetchone()


def get_weight(weight_id: int) -> Optional[sqlite3.Row]:
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT * FROM product_weights WHERE id = ?", (weight_id,))
        return cur.fetchone()


def add_city(name: str):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO cities (name) VALUES (?)", (name,))
        conn.commit()


def update_city(city_id: int, new_name: str):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("UPDATE cities SET name = ? WHERE id = ?", (new_name, city_id))
        conn.commit()


def delete_city(city_id: int):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        # cascade: удалить районы -> товары -> веса
        cur.execute("SELECT id FROM districts WHERE city_id = ?", (city_id,))
        d_ids = [r['id'] for r in cur.fetchall()]
        for did in d_ids:
            delete_district(did)
        cur.execute("DELETE FROM cities WHERE id = ?", (city_id,))
        conn.commit()


def add_district(city_id: int, name: str):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO districts (city_id, name) VALUES (?, ?)", (city_id, name))
        conn.commit()


def update_district(district_id: int, new_name: str):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("UPDATE districts SET name = ? WHERE id = ?", (new_name, district_id))
        conn.commit()


def delete_district(district_id: int):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("SELECT id FROM products WHERE district_id = ?", (district_id,))
        p_ids = [r['id'] for r in cur.fetchall()]
        for pid in p_ids:
            delete_product(pid)
        cur.execute("DELETE FROM districts WHERE id = ?", (district_id,))
        conn.commit()


def add_product(district_id: int, name: str, description: str = ''):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO products (district_id, name, description) VALUES (?, ?, ?)", (district_id, name, description))
        conn.commit()


def update_product(product_id: int, new_name: str):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("UPDATE products SET name = ? WHERE id = ?", (new_name, product_id))
        conn.commit()


def delete_product(product_id: int):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM product_weights WHERE product_id = ?", (product_id,))
        cur.execute("DELETE FROM products WHERE id = ?", (product_id,))
        conn.commit()


def add_weight(product_id: int, weight: str, price: int):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO product_weights (product_id, weight, price) VALUES (?, ?, ?)", (product_id, weight, price))
        conn.commit()


def update_weight(weight_id: int, weight: str, price: int):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("UPDATE product_weights SET weight = ?, price = ? WHERE id = ?", (weight, price, weight_id))
        conn.commit()


def delete_weight(weight_id: int):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM product_weights WHERE id = ?", (weight_id,))
        conn.commit()


# --- Отзывы и платежи ---


def save_review(user_id: int, text: str):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO reviews (user_id, text) VALUES (?, ?)", (user_id, text))
        conn.commit()


def record_payment(user_id: int, product_weight_id: int, amount: int, status: str, comment: Optional[str] = None):
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO payments (user_id, product_weight_id, amount, status, comment, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, product_weight_id, amount, status, comment, datetime.utcnow().isoformat())
        )
        conn.commit()


def create_payment_record(user_id: int, product_weight_id: int, amount: int, status: str, comment: Optional[str] = None) -> int:
    """Создаёт запись в payments и возвращает id записи (autoincrement)."""
    with closing(get_conn()) as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO payments (user_id, product_weight_id, amount, status, comment, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, product_weight_id, amount, status, comment, datetime.utcnow().isoformat())
        )
        pid = cur.lastrowid
        conn.commit()
        return pid


# ---------------------- Генераторы inline-клавиатур ----------------------


def pair_rows_from_buttons(buttons: List[InlineKeyboardButton]) -> List[List[InlineKeyboardButton]]:
    rows: List[List[InlineKeyboardButton]] = []
    i = 0
    while i < len(buttons):
        if i + 1 < len(buttons):
            rows.append([buttons[i], buttons[i + 1]])
            i += 2
        else:
            rows.append([buttons[i]])
            i += 1
    return rows


def kb_start() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Старт", callback_data='start')]])


def kb_main(user_id: int) -> InlineKeyboardMarkup:
    # Кнопка поддержки теперь ведёт по URL на telegram username, который берётся из настроек
    support_username = get_support_username()
    support_btn = InlineKeyboardButton("Поддержка", url=f"https://t.me/{support_username}")

    # Собираем кнопки и формируем строки по 2 кнопки
    btns = [
        InlineKeyboardButton("Выбор города", callback_data='choose_city'),
        support_btn,
        InlineKeyboardButton("Профиль", callback_data=f'profile:{user_id}'),
        InlineKeyboardButton("Оставить отзыв", callback_data='leave_review')
    ]
    if user_id in ADMIN_IDS:
        btns.append(InlineKeyboardButton("Админ меню", callback_data='admin_menu'))
    rows = pair_rows_from_buttons(btns)
    # Добавим отдельную строку с пустой кнопкой (на всякий случай) — не нужно
    return InlineKeyboardMarkup(rows)


def kb_cities() -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(c['name'], callback_data=f'city:{c["id"]}') for c in get_cities()]
    rows = pair_rows_from_buttons(btns)
    # Кнопка Назад внизу, занимает всю строку
    rows.append([InlineKeyboardButton("Назад", callback_data='menu')])
    return InlineKeyboardMarkup(rows)


def kb_districts(city_id: int) -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(d['name'], callback_data=f'district:{d["id"]}') for d in get_districts_by_city(city_id)]
    rows = pair_rows_from_buttons(btns)
    rows.append([InlineKeyboardButton("Назад", callback_data='choose_city')])
    return InlineKeyboardMarkup(rows)


def kb_products(district_id: int) -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(p['name'], callback_data=f'product:{p["id"]}') for p in get_products_by_district(district_id)]
    rows = pair_rows_from_buttons(btns)
    rows.append([InlineKeyboardButton("Назад", callback_data=f'city_of_district:{district_id}')])
    return InlineKeyboardMarkup(rows)


def kb_weights(product_id: int) -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(f"{w['weight']} — {w['price']}р", callback_data=f'weight:{w["id"]}') for w in get_weights_by_product(product_id)]
    rows = pair_rows_from_buttons(btns)
    rows.append([InlineKeyboardButton("Назад", callback_data=f'district_of_product:{product_id}')])
    return InlineKeyboardMarkup(rows)


def kb_payment(product_id: int, weight_id: int, price: int) -> InlineKeyboardMarkup:
    # Две кнопки в первой строке, Назад во второй
    rows = [
        [InlineKeyboardButton("Купить", callback_data=f'buy:{weight_id}:{product_id}'),
         InlineKeyboardButton("Я оплатил по реквизитам", callback_data=f'paid:{weight_id}:{product_id}')],
        [InlineKeyboardButton("Назад", callback_data=f'product:{product_id}')]
    ]
    return InlineKeyboardMarkup(rows)


# ---------------------- Хендлеры ----------------------


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/start — создаёт запись пользователя и предлагает кнопку Старт"""
    user = update.effective_user
    ensure_user(user.id)
    await update.message.reply_text("Добро пожаловать! Нажмите Старт, чтобы продолжить.", reply_markup=kb_start())


async def callback_query_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Главный обработчик callback_query.
    Логика: router по префиксам callback_data.
    """
    query = update.callback_query
    await query.answer()
    data = query.data
    user = query.from_user

    # Главное меню
    if data == 'start' or data == 'menu':
        await query.edit_message_text("Главное меню:", reply_markup=kb_main(user.id))
        return

    # Поддержка -> отправляет id менеджеров (на случай старых кнопок)
    if data == 'support':
        # Если используется старый callback — отправим ссылку/username поддержки
        support_username = get_support_username()
        await context.bot.send_message(user.id, f"Поддержка: https://t.me/{support_username} (@{support_username})")
        return

    # Выбор города -> районы -> товары -> веса -> оплата
    if data == 'choose_city':
        await query.edit_message_text("Выберите город:", reply_markup=kb_cities())
        return

    if data.startswith('city:'):
        city_id = int(data.split(':', 1)[1])
        await query.edit_message_text("Выберите район:", reply_markup=kb_districts(city_id))
        return

    if data.startswith('district:'):
        district_id = int(data.split(':', 1)[1])
        await query.edit_message_text("Выберите товар:", reply_markup=kb_products(district_id))
        return

    if data.startswith('city_of_district:'):
        district_id = int(data.split(':', 1)[1])
        with closing(get_conn()) as conn:
            cur = conn.cursor()
            cur.execute("SELECT city_id FROM districts WHERE id = ?", (district_id,))
            r = cur.fetchone()
            if r:
                await query.edit_message_text("Выберите район:", reply_markup=kb_districts(r['city_id']))
        return

    if data.startswith('product:'):
        product_id = int(data.split(':', 1)[1])
        prod = get_product(product_id)
        text = f"{prod['name']}\n{prod['description']}" if prod else 'Товар'
        await query.edit_message_text(text, reply_markup=kb_weights(product_id))
        return

    if data.startswith('district_of_product:'):
        product_id = int(data.split(':', 1)[1])
        with closing(get_conn()) as conn:
            cur = conn.cursor()
            cur.execute("SELECT district_id FROM products WHERE id = ?", (product_id,))
            r = cur.fetchone()
            if r:
                await query.edit_message_text("Выберите товар:", reply_markup=kb_products(r['district_id']))
        return

    if data.startswith('weight:'):
        # Новое поведение: при выборе веса создаём заказ, показываем прогресс и страницу оплаты
        weight_id = int(data.split(':', 1)[1])
        w = get_weight(weight_id)
        if not w:
            await query.edit_message_text("Ошибка: вес не найден")
            return
        prod = get_product(w['product_id'])
        # Получаем район и город для витрины
        with closing(get_conn()) as conn:
            cur = conn.cursor()
            cur.execute("SELECT d.id as district_id, d.name as district_name, c.id as city_id, c.name as city_name "
                        "FROM districts d JOIN cities c ON d.city_id = c.id "
                        "JOIN products p ON p.district_id = d.id WHERE p.id = ?", (prod['id'],))
            rr = cur.fetchone()
            if rr:
                district_name = rr['district_name']
                city_name = rr['city_name']
            else:
                district_name = 'Район'
                city_name = 'Город'

        # 1) немедленное сообщение
        msg = await context.bot.send_message(chat_id=user.id, text="♻️ 1 минуту, создаём заказ...")

        # 2) через 5 секунд — обновляем сообщение
        await asyncio.sleep(5)
        try:
            await msg.edit_text("Ожидание получения реквизитов..")
        except Exception:
            msg = await context.bot.send_message(chat_id=user.id, text="Ожидание получения реквизитов..")

        # 3) создаём запись платежа в БД и генерируем номера/txid
        price = int(w['price'])
        user_id = user.id
        # Сохраняем первоначальную сумму без комиссии, статус created
        payment_db_id = create_payment_record(user_id=user_id, product_weight_id=weight_id, amount=price, status='created')
        order_number = ORDER_OFFSET + payment_db_id
        request_number = REQUEST_OFFSET + payment_db_id
        txid = f"np5-{random.randint(100,999)}-{random.randint(100000,999999)}"
        amount_with_fee = price + FEE

        # 4) Формируем страницу оплаты — убираем часть в скобках (Отсчёт с ...)
        summary_text = (
            f"Оплата заказа #{order_number}\n\n"
            f"Витрина: 🏡 {city_name} , {district_name}\n\n"
            f"Товар: {prod['name']}\n"
            f"Кол-во: 1\n"
            f"Стоимость: {price} ₽ — {w['weight']}\n\n"
            f"Промокод: Нет\n"
            f"Скидка: 0.0 ₽\n\n"
            f"Финальная сумма: {price} ₽"
        )
        await context.bot.send_message(chat_id=user.id, text=summary_text)

        # 5) Сообщение с реквизитами
        pay_text = (
            f"Создана заявка #{request_number}\n"
            f"TxID: {txid}\n\n"
            f"💵 Оплатите: {amount_with_fee} ₽\n"
            f"💳 Реквизиты для оплаты: \n"
            f"Юmoney:\n"
            f"Cryptobot:\n\n"
            f"Проверка по чеку и комментарию.\n"
            f"Обязательно укажите в платеже ваш id: {user_id}.\n"
            f"Оплачивайте точную сумму в заявке, иначе рискуете потерять деньги. Время на оплату - 30 минут, если не успеваете пересоздайте заявку."
        )

        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("Проверить оплату", callback_data=f'pay_check:{payment_db_id}'),
             InlineKeyboardButton("Отменить заказ", callback_data=f'pay_cancel:{payment_db_id}')] 
        ])

        await context.bot.send_message(chat_id=user.id, text=pay_text, reply_markup=kb)
        return

    # Покупка (оплата через баланс)
    if data.startswith('buy:'):
        _, weight_id_s, product_id_s = data.split(':')
        weight_id = int(weight_id_s)
        product_id = int(product_id_s)
        w = get_weight(weight_id)
        if not w:
            await query.edit_message_text("Ошибка: вес не найден")
            return
        price = int(w['price'])
        uid = user.id
        if price <= 0:
            record_payment(uid, weight_id, price, 'paid_free')
            await query.edit_message_text("Покупка оформлена (цена 0). Спасибо!")
            return
        if deduct_balance(uid, price):
            record_payment(uid, weight_id, price, 'paid')
            await query.edit_message_text(f"Оплата {price}р успешно списана с вашего баланса. Покупка оформлена.")
        else:
            await query.edit_message_text("Недостаточно средств на балансе. Пополните баланс и повторите попытку.")
        return

    # Пользователь сообщил, что оплатил по реквизитам
    if data.startswith('paid:'):
        _, weight_id_s, product_id_s = data.split(':')
        weight_id = int(weight_id_s)
        product_id = int(product_id_s)
        w = get_weight(weight_id)
        prod = get_product(product_id)
        uid = user.id
        record_payment(uid, weight_id, int(w['price']), 'pending_manual')
        pay_details = get_payment_details()
        note = (f"Пользователь @{user.username or user.full_name} (id={uid}) сообщил об оплате.\n"
                f"Товар: {prod['name']}\nВес: {w['weight']}\nСумма: {w['price']}р\n\nРеквизиты:\n{pay_details}")
        for aid in ADMIN_IDS:
            try:
                await context.bot.send_message(aid, note)
            except Exception as e:
                logger.exception(f"Не удалось уведомить админа {aid}: {e}")
        await query.edit_message_text("Мы уведомили администратора. Ожидайте подтверждения.")
        return

    # Обработка кнопки проверки оплаты
    if data.startswith('pay_check:'):
        parts = data.split(':')
        if len(parts) != 2:
            await query.answer('Ошибка проверки', show_alert=True)
            return
        pay_id = int(parts[1])
        with closing(get_conn()) as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM payments WHERE id = ?", (pay_id,))
            r = cur.fetchone()
            if not r:
                await context.bot.send_message(user.id, 'Заявка не найдена')
                return
            status = r['status']
            if status in ('paid', 'paid_free'):
                await context.bot.send_message(user.id, f'Заявка #{REQUEST_OFFSET + pay_id} оплачена. Спасибо!')
            else:
                await context.bot.send_message(user.id, f'Заявка #{REQUEST_OFFSET + pay_id} не оплаченa. Статус: {status}.\nАдмин проверит вручную.')
        return

    # Обработка отмены заявки
    if data.startswith('pay_cancel:'):
        parts = data.split(':')
        if len(parts) != 2:
            await query.answer('Ошибка отмены', show_alert=True)
            return
        pay_id = int(parts[1])
        with closing(get_conn()) as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM payments WHERE id = ?", (pay_id,))
            r = cur.fetchone()
            if not r:
                await context.bot.send_message(user.id, 'Заявка не найдена')
                return
            cur.execute("UPDATE payments SET status = ? WHERE id = ?", ('cancelled', pay_id))
            conn.commit()
        await context.bot.send_message(user.id, f'Заявка #{REQUEST_OFFSET + pay_id} отменена.')
        # Уведомим админов о том, что пользователь отменил заявку
        for aid in ADMIN_IDS:
            try:
                await context.bot.send_message(aid, f"Пользователь {user.id} отменил заявку #{REQUEST_OFFSET + pay_id}")
            except Exception:
                pass
        return

    # Профиль
    if data.startswith('profile:'):
        uid = int(data.split(':', 1)[1])
        bal = get_balance(uid)
        payment_text = get_payment_details()
        text = f"Баланс: {bal}р\nID: {uid}\n\nДля пополнения баланса отправьте деньги на:\n{payment_text}"
        await query.edit_message_text(text, reply_markup=kb_main(user.id))
        return

    # Оставить отзыв
    if data == 'leave_review':
        context.user_data['awaiting_review'] = True
        await context.bot.send_message(user.id, 'Пожалуйста, отправьте ваш отзыв. Он будет переслан администрации.')
        return

    # ---------------- Админское меню и CRUD ----------------
    if data == 'admin_menu':
        if user.id not in ADMIN_IDS:
            await query.answer('Доступ запрещён', show_alert=True)
            return
        btns = [
            InlineKeyboardButton('Города', callback_data='admin:cities'),
            InlineKeyboardButton('Районы', callback_data='admin:districts'),
            InlineKeyboardButton('Товары', callback_data='admin:products'),
            InlineKeyboardButton('Веса/Цены', callback_data='admin:weights'),
            InlineKeyboardButton('Реквизиты оплаты', callback_data='admin:payment'),
            InlineKeyboardButton('Контакт поддержки', callback_data='admin:support'),
            InlineKeyboardButton('Назад', callback_data='menu')
        ]
        rows = pair_rows_from_buttons(btns)
        # Если последний элемент появился в одиночной строке (например Назад), оставить его
        await query.edit_message_text('Админ-меню:', reply_markup=InlineKeyboardMarkup(rows))
        return

    # Admin: Города
    if data == 'admin:cities':
        if user.id not in ADMIN_IDS:
            await query.answer('Доступ запрещён', show_alert=True)
            return
        btns = []
        for c in get_cities():
            btns.append(InlineKeyboardButton(c['name'], callback_data=f'admin:city:edit:{c["id"]}'))
            btns.append(InlineKeyboardButton('🗑️', callback_data=f'admin:city:del:{c["id"]}'))
        rows = pair_rows_from_buttons(btns)
        rows.append([InlineKeyboardButton('Добавить город', callback_data='admin:city:add')])
        rows.append([InlineKeyboardButton('Назад', callback_data='admin_menu')])
        await query.edit_message_text('Города (нажмите имя для редактирования):', reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith('admin:city:edit:'):
        if user.id not in ADMIN_IDS:
            await query.answer('Доступ запрещён', show_alert=True)
            return
        city_id = int(data.split(':')[-1])
        context.user_data['admin_action'] = ('edit', 'city', city_id)
        await context.bot.send_message(user.id, 'Отправьте новое название города:')
        return

    if data.startswith('admin:city:del:'):
        if user.id not in ADMIN_IDS:
            await query.answer('Доступ запрещён', show_alert=True)
            return
        city_id = int(data.split(':')[-1])
        delete_city(city_id)
        await query.answer('Город удалён')
        await callback_query_handler(update, context)
        return

    if data == 'admin:city:add':
        context.user_data['admin_action'] = ('add', 'city', None)
        await context.bot.send_message(user.id, 'Отправьте название нового города:')
        return

    # Admin: Районы
    if data == 'admin:districts':
        if user.id not in ADMIN_IDS:
            await query.answer('Доступ запрещён', show_alert=True)
            return
        btns = [InlineKeyboardButton(c['name'], callback_data=f'admin:districts:city:{c["id"]}') for c in get_cities()]
        rows = pair_rows_from_buttons(btns)
        rows.append([InlineKeyboardButton('Назад', callback_data='admin_menu')])
        await query.edit_message_text('Выберите город для управления районами:', reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith('admin:districts:city:'):
        city_id = int(data.split(':')[-1])
        btns = []
        for d in get_districts_by_city(city_id):
            btns.append(InlineKeyboardButton(d['name'], callback_data=f'admin:district:edit:{d["id"]}'))
            btns.append(InlineKeyboardButton('🗑️', callback_data=f'admin:district:del:{d["id"]}'))
        rows = pair_rows_from_buttons(btns)
        rows.append([InlineKeyboardButton('Добавить район', callback_data=f'admin:district:add:{city_id}')])
        rows.append([InlineKeyboardButton('Назад', callback_data='admin:districts')])
        await query.edit_message_text('Районы:', reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith('admin:district:edit:'):
        district_id = int(data.split(':')[-1])
        context.user_data['admin_action'] = ('edit', 'district', district_id)
        await context.bot.send_message(user.id, 'Отправьте новое название района:')
        return

    if data.startswith('admin:district:del:'):
        district_id = int(data.split(':')[-1])
        delete_district(district_id)
        await query.answer('Район удалён')
        await callback_query_handler(update, context)
        return

    if data.startswith('admin:district:add:'):
        city_id = int(data.split(':')[-1])
        context.user_data['admin_action'] = ('add', 'district', city_id)
        await context.bot.send_message(user.id, f'Отправьте название нового района для города id={city_id}:')
        return

    # Admin: Товары
    if data == 'admin:products':
        rows = []
        with closing(get_conn()) as conn:
            cur = conn.cursor()
            cur.execute("SELECT d.id as id, d.name as name, c.name as city_name FROM districts d JOIN cities c ON d.city_id = c.id ORDER BY c.name")
            btns = [InlineKeyboardButton(f"{r['name']} ({r['city_name']})", callback_data=f'admin:products:district:{r["id"]}') for r in cur.fetchall()]
        rows = pair_rows_from_buttons(btns)
        rows.append([InlineKeyboardButton('Назад', callback_data='admin_menu')])
        await query.edit_message_text('Выберите район для управления товарами:', reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith('admin:products:district:'):
        district_id = int(data.split(':')[-1])
        btns = []
        for p in get_products_by_district(district_id):
            btns.append(InlineKeyboardButton(p['name'], callback_data=f'admin:product:edit:{p["id"]}'))
            btns.append(InlineKeyboardButton('🗑️', callback_data=f'admin:product:del:{p["id"]}'))
        rows = pair_rows_from_buttons(btns)
        rows.append([InlineKeyboardButton('Добавить товар', callback_data=f'admin:product:add:{district_id}')])
        rows.append([InlineKeyboardButton('Назад', callback_data='admin:products')])
        await query.edit_message_text('Товары в районе:', reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith('admin:product:edit:'):
        product_id = int(data.split(':')[-1])
        context.user_data['admin_action'] = ('edit', 'product', product_id)
        await context.bot.send_message(user.id, 'Отправьте новое название товара:')
        return

    if data.startswith('admin:product:del:'):
        product_id = int(data.split(':')[-1])
        delete_product(product_id)
        await query.answer('Товар удалён')
        await callback_query_handler(update, context)
        return

    if data.startswith('admin:product:add:'):
        district_id = int(data.split(':')[-1])
        context.user_data['admin_action'] = ('add', 'product', district_id)
        await context.bot.send_message(user.id, f'Отправьте название нового товара для района id={district_id}:')
        return

    # Admin: Веса/Цены
    if data == 'admin:weights':
        rows = []
        with closing(get_conn()) as conn:
            cur = conn.cursor()
            cur.execute("SELECT p.id as id, p.name as name, d.name as district_name FROM products p JOIN districts d ON p.district_id = d.id ORDER BY d.name")
            btns = [InlineKeyboardButton(f"{r['name']} ({r['district_name']})", callback_data=f'admin:weights:product:{r["id"]}') for r in cur.fetchall()]
        rows = pair_rows_from_buttons(btns)
        rows.append([InlineKeyboardButton('Назад', callback_data='admin_menu')])
        await query.edit_message_text('Выберите товар для управления весами/ценами:', reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith('admin:weights:product:'):
        product_id = int(data.split(':')[-1])
        btns = []
        for w in get_weights_by_product(product_id):
            btns.append(InlineKeyboardButton(f"{w['weight']} — {w['price']}р", callback_data=f'admin:weight:edit:{w["id"]}'))
            btns.append(InlineKeyboardButton('🗑️', callback_data=f'admin:weight:del:{w["id"]}'))
        rows = pair_rows_from_buttons(btns)
        rows.append([InlineKeyboardButton('Добавить вес/цену', callback_data=f'admin:weight:add:{product_id}')])
        rows.append([InlineKeyboardButton('Назад', callback_data='admin:weights')])
        await query.edit_message_text('Веса/цены:', reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith('admin:weight:edit:'):
        weight_id = int(data.split(':')[-1])
        context.user_data['admin_action'] = ('edit', 'weight', weight_id)
        await context.bot.send_message(user.id, 'Отправьте новые значения в формате: вес;цена (например: 0.5г;150)')
        return

    if data.startswith('admin:weight:del:'):
        weight_id = int(data.split(':')[-1])
        delete_weight(weight_id)
        await query.answer('Вес/цена удалены')
        await callback_query_handler(update, context)
        return

    if data.startswith('admin:weight:add:'):
        product_id = int(data.split(':')[-1])
        context.user_data['admin_action'] = ('add', 'weight', product_id)
        await context.bot.send_message(user.id, 'Отправьте параметры в формате: вес;цена (например: 0.5г;100)')
        return

    # Admin: Реквизиты оплаты
    if data == 'admin:payment':
        if user.id not in ADMIN_IDS:
            await query.answer('Доступ запрещён', show_alert=True)
            return
        context.user_data['admin_action'] = ('edit', 'payment', None)
        cur_text = get_payment_details()
        await context.bot.send_message(user.id, 'Текущее значение реквизитов:\n\n' + cur_text + '\n\nОтправьте новый текст для реквизитов:')
        return

    # Admin: Контакт поддержки
    if data == 'admin:support':
        if user.id not in ADMIN_IDS:
            await query.answer('Доступ запрещён', show_alert=True)
            return
        context.user_data['admin_action'] = ('edit', 'support', None)
        cur_text = get_support_username()
        await context.bot.send_message(user.id, f'Текущий username поддержки: @{cur_text}\n\nОтправьте новый username (без @ или с @):')
        return

    # Неизвестный callback
    await query.answer('Неизвестная операция', show_alert=True)


async def text_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Обрабатывает:
    - отзывы (если ожидание review активировано)
    - выполнения админ-команд (add/edit), сохранение изменений
    - admin команда /add_balance (админ может пополнить баланс вручную)
    """
    user = update.effective_user
    text = update.message.text.strip()

    # REVIEW
    if context.user_data.get('awaiting_review'):
        context.user_data.pop('awaiting_review', None)
        save_review(user.id, text)
        for aid in ADMIN_IDS:
            try:
                await context.bot.send_message(aid, f"Новый отзыв от @{user.username or user.full_name} (id={user.id}):\n\n{text}")
            except Exception as e:
                logger.exception(f"Не удалось отправить отзыв админу {aid}: {e}")
        await update.message.reply_text('Спасибо! Ваш отзыв отправлен администрации.')
        return

    # Admin actions (add/edit) — ожидание текста
    admin_action = context.user_data.get('admin_action')
    if admin_action and user.id in ADMIN_IDS:
        op, kind, obj = admin_action
        try:
            if op == 'edit' and kind == 'city':
                update_city(int(obj), text)
                await update.message.reply_text('Название города обновлено.')
            elif op == 'add' and kind == 'city':
                add_city(text)
                await update.message.reply_text('Город добавлен.')
            elif op == 'edit' and kind == 'district':
                update_district(int(obj), text)
                await update.message.reply_text('Название района обновлено.')
            elif op == 'add' and kind == 'district':
                add_district(int(obj), text)
                await update.message.reply_text('Район добавлен.')
            elif op == 'edit' and kind == 'product':
                update_product(int(obj), text)
                await update.message.reply_text('Название товара обновлено.')
            elif op == 'add' and kind == 'product':
                add_product(int(obj), text)
                await update.message.reply_text('Товар добавлен.')
            elif op == 'edit' and kind == 'weight':
                weight, price = [s.strip() for s in text.split(';', 1)]
                update_weight(int(obj), weight, int(price))
                await update.message.reply_text('Вес/цена обновлены.')
            elif op == 'add' and kind == 'weight':
                weight, price = [s.strip() for s in text.split(';', 1)]
                add_weight(int(obj), weight, int(price))
                await update.message.reply_text('Вес/цена добавлены.')
            elif op == 'edit' and kind == 'payment':
                set_payment_details(text)
                await update.message.reply_text('Реквизиты оплаты обновлены.')
            elif op == 'edit' and kind == 'support':
                # Сохраняем username поддержки (без @)
                set_support_username(text)
                await update.message.reply_text('Контакт поддержки обновлён.')
            else:
                await update.message.reply_text('Неизвестная админ-операция.')
        except Exception as e:
            logger.exception(f"Ошибка при выполнении админ-операции: {e}")
            await update.message.reply_text('Произошла ошибка. Проверьте формат и повторите.')
        finally:
            context.user_data.pop('admin_action', None)
        return

    # Команда пополнения баланса админом (вручную): /add_balance <user_id> <amount>
    if text.startswith('/add_balance') and user.id in ADMIN_IDS:
        parts = text.split()
        if len(parts) != 3:
            await update.message.reply_text('Использование: /add_balance <user_id> <amount>')
            return
        try:
            uid = int(parts[1])
            amt = int(parts[2])
            add_balance(uid, amt)
            await update.message.reply_text(f'Баланс пользователя {uid} увеличен на {amt}р')
        except Exception:
            await update.message.reply_text('Неверные параметры')
        return

    # Не распознано
    await update.message.reply_text('Сообщение принято. Если вы хотели оставить отзыв — нажмите "Оставить отзыв" в меню.')


# ---------------------- Запуск приложения ----------------------


def main():
    init_db()
    logger.info('База данных инициализирована.')

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler('start', start_cmd))
    app.add_handler(CallbackQueryHandler(callback_query_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message_handler))

    logger.info('Запуск бота...')
    app.run_polling()


if __name__ == '__main__':
    main()
