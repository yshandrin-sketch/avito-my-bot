import os
import asyncio
import aiohttp
import sqlite3
import time
from datetime import datetime

from aiogram import Bot, Dispatcher, executor, types
from aiogram.contrib.fsm_storage.memory import MemoryStorage
from aiogram.dispatcher import FSMContext
from aiogram.dispatcher.filters import Text
from aiogram.dispatcher.filters.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from dotenv import load_dotenv

# Для расписания
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
import pytz

import avito_parser as parser
from middlewares import AccessMiddleware

load_dotenv()
TELEGRAM_TOKEN = os.getenv('TELEGRAM_TOKEN')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')

# ========== БАЗА ДАННЫХ ==========
def init_db():
    conn = sqlite3.connect('avito_bot.db')
    c = conn.cursor()
    # Таблица отправленных объявлений
    c.execute('''CREATE TABLE IF NOT EXISTS sent_ads
                 (url TEXT PRIMARY KEY, price INTEGER, title TEXT, date TEXT)''')
    # Таблица избранного
    c.execute('''CREATE TABLE IF NOT EXISTS favorites
                 (user_id INTEGER, url TEXT, price INTEGER, title TEXT, date TEXT)''')
    # Таблица активных поисков
    c.execute('''CREATE TABLE IF NOT EXISTS searches
                 (chat_id INTEGER, query TEXT, price INTEGER, city TEXT, url TEXT, active INTEGER)''')
    # Таблица настроек уведомлений
    c.execute('''CREATE TABLE IF NOT EXISTS notif_settings
                 (chat_id INTEGER PRIMARY KEY, times TEXT, enabled INTEGER)''')
    conn.commit()
    conn.close()

init_db()

# ========== КОНСТАНТЫ ==========
URL = None
PRICE = 0
TIME = 1  # минуты между проверками
SEARCHING = False
SEARCH_QUERY = ""
ACTIVE_SEARCHES = {}  # {chat_id: {"query": "...", "price": 15000, "url": "..."}}
USER_SETTINGS = {}    # {chat_id: {"notif_times": ["09:00", "21:00"], "notif_enabled": True}}

# Планировщик
scheduler = AsyncIOScheduler(timezone=pytz.timezone('Europe/Moscow'))

OPENROUTER_API_KEY = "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"
AI_MODEL = "stepfun/step-3.5-flash:free"

bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher(bot, storage=MemoryStorage())
dp.middleware.setup(AccessMiddleware(TELEGRAM_CHAT_ID))

# ========== ЗАГРУЗКА НАСТРОЕК ИЗ БД ==========
def load_notif_settings():
    try:
        conn = sqlite3.connect('avito_bot.db')
        c = conn.cursor()
        c.execute("SELECT chat_id, times, enabled FROM notif_settings")
        rows = c.fetchall()
        for chat_id, times_str, enabled in rows:
            times = times_str.split(',') if times_str else ["09:00", "21:00"]
            USER_SETTINGS[chat_id] = {
                "notif_times": times,
                "notif_enabled": bool(enabled)
            }
            if enabled:
                setup_notification_jobs(chat_id)
        conn.close()
        print(f"⏰ Загружено {len(rows)} настроек уведомлений")
    except Exception as e:
        print(f"Ошибка загрузки настроек: {e}")

def save_notif_settings(chat_id):
    try:
        conn = sqlite3.connect('avito_bot.db')
        c = conn.cursor()
        if chat_id in USER_SETTINGS:
            times = ','.join(USER_SETTINGS[chat_id].get("notif_times", ["09:00", "21:00"]))
            enabled = 1 if USER_SETTINGS[chat_id].get("notif_enabled", False) else 0
            c.execute("INSERT OR REPLACE INTO notif_settings (chat_id, times, enabled) VALUES (?, ?, ?)",
                      (chat_id, times, enabled))
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"Ошибка сохранения настроек: {e}")

# ========== КЛАВИАТУРЫ ==========
def get_main_keyboard():
    keyboard = ReplyKeyboardMarkup(resize_keyboard=True)
    keyboard.add(KeyboardButton("🔍 Новый поиск"), KeyboardButton("📊 Статистика"))
    keyboard.add(KeyboardButton("⭐ Избранное"), KeyboardButton("🛑 Стоп"))
    keyboard.add(KeyboardButton("⏰ Уведомления"), KeyboardButton("❓ Помощь"))
    return keyboard

def get_city_keyboard():
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        InlineKeyboardButton("Москва", callback_data="city_moskva"),
        InlineKeyboardButton("Питер", callback_data="city_spb"),
        InlineKeyboardButton("Новосибирск", callback_data="city_novosibirsk"),
        InlineKeyboardButton("Екатеринбург", callback_data="city_ekaterinburg"),
        InlineKeyboardButton("Казань", callback_data="city_kazan"),
        InlineKeyboardButton("Нижний Новгород", callback_data="city_nizhniy_novgorod")
    )
    return keyboard

def get_fav_keyboard(url):
    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("⭐ Добавить в избранное", callback_data=f"fav_{url}"))
    return keyboard

# ========== ФУНКЦИИ ==========
def build_avito_url(query, max_price, city="moskva"):
    """Строит ссылку для Авито из поискового запроса"""
    formatted_query = query.replace(' ', '+')
    base_url = f"https://www.avito.ru/{city}"
    url = f"{base_url}?q={formatted_query}&pmin=0&pmax={max_price}"
    return url

def save_to_db(url, price, title):
    """Сохраняет отправленное объявление в БД"""
    try:
        conn = sqlite3.connect('avito_bot.db')
        c = conn.cursor()
        c.execute("INSERT OR IGNORE INTO sent_ads (url, price, title, date) VALUES (?, ?, ?, ?)",
                  (url, price, title, datetime.now().isoformat()))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"Ошибка сохранения в БД: {e}")
        return False

def is_sent(url):
    """Проверял ли уже объявление"""
    try:
        conn = sqlite3.connect('avito_bot.db')
        c = conn.cursor()
        c.execute("SELECT url FROM sent_ads WHERE url = ?", (url,))
        result = c.fetchone()
        conn.close()
        return result is not None
    except:
        return False

def save_favorite(user_id, url, price, title):
    """Сохраняет в избранное"""
    try:
        conn = sqlite3.connect('avito_bot.db')
        c = conn.cursor()
        c.execute("INSERT OR IGNORE INTO favorites (user_id, url, price, title, date) VALUES (?, ?, ?, ?, ?)",
                  (user_id, url, price, title, datetime.now().isoformat()))
        conn.commit()
        conn.close()
        return True
    except:
        return False

def get_favorites(user_id):
    """Получает избранное"""
    try:
        conn = sqlite3.connect('avito_bot.db')
        c = conn.cursor()
        c.execute("SELECT url, price, title FROM favorites WHERE user_id = ? ORDER BY date DESC LIMIT 10", (user_id,))
        result = c.fetchall()
        conn.close()
        return result
    except:
        return []

def get_stats():
    """Получает статистику по ценам"""
    try:
        conn = sqlite3.connect('avito_bot.db')
        c = conn.cursor()
        c.execute("SELECT AVG(price), MIN(price), MAX(price), COUNT(*) FROM sent_ads")
        avg, min_price, max_price, count = c.fetchone()
        conn.close()
        return {"avg": round(avg) if avg else 0, "min": min_price or 0, "max": max_price or 0, "count": count or 0}
    except:
        return {"avg": 0, "min": 0, "max": 0, "count": 0}

async def analyze_with_ai(description, price):
    """AI анализирует объявление"""
    prompt = f"Оцени это объявление о продаже велосипедной вилки: '{description[:200]}', цена {price} руб. Стоит ли покупать? Ответь кратко 1-2 предложения."
    
    try:
        async with aiohttp.ClientSession() as session:
            headers = {
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type": "application/json"
            }
            data = {
                "model": AI_MODEL,
                "messages": [
                    {"role": "system", "content": "Ты эксперт по велосипедам. Отвечай кратко по делу."},
                    {"role": "user", "content": prompt}
                ],
                "max_tokens": 100
            }
            
            async with session.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=data) as response:
                if response.status == 200:
                    result = await response.json()
                    if "choices" in result and len(result["choices"]) > 0:
                        return result["choices"][0]["message"]["content"]
    except:
        pass
    return "🤖 Не удалось проанализировать"

# ========== ФУНКЦИИ ДЛЯ УВЕДОМЛЕНИЙ ==========
def setup_notification_jobs(chat_id):
    """Настраивает задачи для уведомлений"""
    if chat_id not in USER_SETTINGS or not USER_SETTINGS[chat_id].get("notif_enabled"):
        return
    
    times = USER_SETTINGS[chat_id].get("notif_times", ["09:00", "21:00"])
    
    for time_str in times:
        try:
            hour, minute = map(int, time_str.split(':'))
            # Добавляем задачу в планировщик
            scheduler.add_job(
                send_scheduled_notification,
                CronTrigger(hour=hour, minute=minute),
                args=[chat_id],
                id=f"notif_{chat_id}_{hour}_{minute}",
                replace_existing=True
            )
            print(f"✅ Уведомление для {chat_id} установлено на {time_str}")
        except Exception as e:
            print(f"Ошибка установки уведомления: {e}")

def remove_notification_jobs(chat_id):
    """Удаляет все задачи уведомлений для чата"""
    jobs = scheduler.get_jobs()
    for job in jobs:
        if job.id and job.id.startswith(f"notif_{chat_id}_"):
            job.remove()
            print(f"❌ Уведомления для {chat_id} удалены")

async def send_scheduled_notification(chat_id):
    """Отправляет плановое уведомление"""
    try:
        if chat_id in ACTIVE_SEARCHES:
            search = ACTIVE_SEARCHES[chat_id]
            stats = get_stats()
            await bot.send_message(
                chat_id=chat_id,
                text=f"⏰ **Плановое уведомление**\n\n"
                     f"🔍 Ищем: {search['query']}\n"
                     f"📊 Статистика:\n"
                     f"• Найдено: {stats['count']} объявлений\n"
                     f"• Средняя цена: {stats['avg']} руб\n\n"
                     f"/stop - остановить поиск",
                parse_mode="Markdown"
            )
        else:
            await bot.send_message(
                chat_id=chat_id,
                text="⏰ **Нет активного поиска**\n/search - начать поиск",
                parse_mode="Markdown"
            )
    except Exception as e:
        print(f"Ошибка отправки уведомления: {e}")

# ========== СОСТОЯНИЯ ==========
class SearchParameters(StatesGroup):
    query = State()
    price = State()
    city = State()

class NotificationSettings(StatesGroup):
    waiting_for_times = State()

# ========== ОБРАБОТЧИКИ ==========
@dp.message_handler(commands=['start', 'help'])
async def send_welcome(message: types.Message):
    await message.answer(
        f"🚀 **Мега-парсер Авито v3.0**\n\n"
        f"🔍 Ищу вилки и всё что скажешь\n"
        f"📸 Присылаю фото\n"
        f"🤖 AI оценивает цену\n"
        f"⭐ Избранное\n"
        f"⏰ Уведомления по расписанию\n\n"
        f"**Команды:**\n"
        f"/search - новый поиск\n"
        f"/stats - статистика цен\n"
        f"/favorites - избранное\n"
        f"/notif - настройка уведомлений\n"
        f"/stop - остановить поиск\n"
        f"/menu - главное меню",
        parse_mode="Markdown",
        reply_markup=get_main_keyboard()
    )

@dp.message_handler(commands=['menu'])
@dp.message_handler(lambda message: message.text == "❓ Помощь")
async def show_menu(message: types.Message):
    await send_welcome(message)

@dp.message_handler(commands=['search'])
@dp.message_handler(lambda message: message.text == "🔍 Новый поиск")
async def search_start(message: types.Message, state: FSMContext):
    global SEARCHING
    SEARCHING = False
    await asyncio.sleep(1)
    await message.answer(
        "🔍 **Что ищем?**\n"
        "Напиши словами, например:\n"
        "• `вилка rockshox judy silver 29`\n"
        "• `рама велосипедная 19 дюймов`\n"
        "• `rockshox reba`",
        parse_mode="Markdown"
    )
    await state.set_state(SearchParameters.query.state)

@dp.message_handler(commands=['stop'])
@dp.message_handler(lambda message: message.text == "🛑 Стоп")
async def stop_search(message: types.Message):
    global SEARCHING, URL, PRICE, SEARCH_QUERY
    SEARCHING = False
    URL = None
    PRICE = 0
    SEARCH_QUERY = ""
    if message.chat.id in ACTIVE_SEARCHES:
        del ACTIVE_SEARCHES[message.chat.id]
    await message.answer("🛑 Поиск остановлен", reply_markup=get_main_keyboard())

@dp.message_handler(commands=['stats'])
@dp.message_handler(lambda message: message.text == "📊 Статистика")
async def show_stats(message: types.Message):
    stats = get_stats()
    await message.answer(
        f"📊 **Статистика найденного:**\n\n"
        f"📦 Всего объявлений: {stats['count']}\n"
        f"💰 Средняя цена: {stats['avg']} руб\n"
        f"📉 Минимум: {stats['min']} руб\n"
        f"📈 Максимум: {stats['max']} руб",
        parse_mode="Markdown"
    )

@dp.message_handler(commands=['favorites'])
@dp.message_handler(lambda message: message.text == "⭐ Избранное")
async def show_favorites(message: types.Message):
    favs = get_favorites(message.from_user.id)
    if not favs:
        await message.answer("⭐ В избранном пока пусто")
        return
    
    for url, price, title in favs:
        await message.answer(
            f"⭐ **{title[:50]}**\n"
            f"💰 {price} руб\n"
            f"🔗 {url}",
            parse_mode="Markdown"
        )

# ========== УВЕДОМЛЕНИЯ ==========
@dp.message_handler(commands=['notif'])
@dp.message_handler(lambda message: message.text == "⏰ Уведомления")
async def notif_settings(message: types.Message):
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        InlineKeyboardButton("🕐 Установить время", callback_data="notif_set_time"),
        InlineKeyboardButton("✅ Включить", callback_data="notif_on"),
        InlineKeyboardButton("❌ Выключить", callback_data="notif_off"),
        InlineKeyboardButton("📊 Статус", callback_data="notif_status")
    )
    await message.answer("⏰ **Настройка уведомлений**\n\nВыбери действие:", 
                         reply_markup=keyboard, parse_mode="Markdown")

@dp.callback_query_handler(lambda c: c.data.startswith('notif_'))
async def notif_callback(callback: types.CallbackQuery):
    action = callback.data.replace('notif_', '')
    chat_id = callback.from_user.id
    
    if action == "set_time":
        await callback.message.answer("🕐 **Введи время для уведомлений**\nФормат: ЧЧ:ММ, ЧЧ:ММ\nНапример: `09:00, 21:00`", 
                                     parse_mode="Markdown")
        await NotificationSettings.waiting_for_times.set()
    
    elif action == "on":
        if chat_id not in USER_SETTINGS:
            USER_SETTINGS[chat_id] = {"notif_times": ["09:00", "21:00"], "notif_enabled": True}
        else:
            USER_SETTINGS[chat_id]["notif_enabled"] = True
        setup_notification_jobs(chat_id)
        save_notif_settings(chat_id)
        await callback.message.answer("✅ Уведомления включены")
    
    elif action == "off":
        if chat_id in USER_SETTINGS:
            USER_SETTINGS[chat_id]["notif_enabled"] = False
            remove_notification_jobs(chat_id)
            save_notif_settings(chat_id)
        await callback.message.answer("❌ Уведомления выключены")
    
    elif action == "status":
        if chat_id in USER_SETTINGS and USER_SETTINGS[chat_id].get("notif_enabled"):
            times = ", ".join(USER_SETTINGS[chat_id].get("notif_times", ["09:00", "21:00"]))
            await callback.message.answer(f"📊 **Уведомления:** ВКЛ\n🕐 **Время:** {times}", parse_mode="Markdown")
        else:
            await callback.message.answer("📊 **Уведомления:** ВЫКЛ", parse_mode="Markdown")
    
    await bot.answer_callback_query(callback.id)

@dp.message_handler(state=NotificationSettings.waiting_for_times)
async def set_notif_times(message: types.Message, state: FSMContext):
    try:
        times = [t.strip() for t in message.text.split(',')]
        # Проверка формата
        valid_times = []
        for t in times:
            datetime.strptime(t, "%H:%M")  # Проверяем что время корректное
            valid_times.append(t)
        
        chat_id = message.from_user.id
        if chat_id not in USER_SETTINGS:
            USER_SETTINGS[chat_id] = {}
        
        USER_SETTINGS[chat_id]["notif_times"] = valid_times
        USER_SETTINGS[chat_id]["notif_enabled"] = True
        
        # Перезапускаем задачи с новым временем
        remove_notification_jobs(chat_id)
        setup_notification_jobs(chat_id)
        save_notif_settings(chat_id)
        
        await message.answer(f"✅ Время уведомлений установлено: {', '.join(valid_times)}")
        await state.finish()
    except Exception as e:
        await message.answer(f"❌ Ошибка формата. Используй ЧЧ:ММ, ЧЧ:ММ\nНапример: 09:00, 21:00")

# ========== ПОИСК ==========
@dp.message_handler(state=SearchParameters.query)
async def get_query(message: types.Message, state: FSMContext):
    if len(message.text) < 3:
        await message.answer("Слишком короткий запрос. Напиши что-то конкретнее")
        return
    
    await state.update_data(query=message.text)
    await message.answer("💰 **Введи максимальную цену** (только число, например: 15000)", parse_mode="Markdown")
    await state.set_state(SearchParameters.price.state)

@dp.message_handler(lambda message: not message.text.isdigit(), state=SearchParameters.price)
async def get_price_invalid(message: types.Message, state: FSMContext):
    await message.reply("❌ Это не число. Введи цену цифрами")

@dp.message_handler(lambda message: message.text.isdigit(), state=SearchParameters.price)
async def get_price_valid(message: types.Message, state: FSMContext):
    await state.update_data(price=int(message.text))
    await message.answer("🏙 **Выбери город**", reply_markup=get_city_keyboard())
    await state.set_state(SearchParameters.city.state)

@dp.callback_query_handler(lambda c: c.data.startswith('city_'), state=SearchParameters.city)
async def process_city(callback_query: types.CallbackQuery, state: FSMContext):
    city = callback_query.data.replace('city_', '')
    await state.update_data(city=city)
    await bot.answer_callback_query(callback_query.id)
    await bot.delete_message(callback_query.from_user.id, callback_query.message.message_id)
    await start_search(callback_query.message, state)

@dp.message_handler(commands=['skip'], state=SearchParameters.city)
async def skip_city(message: types.Message, state: FSMContext):
    await state.update_data(city="moskva")
    await start_search(message, state)

async def start_search(message: types.Message, state: FSMContext):
    user_data = await state.get_data()
    query = user_data.get('query')
    price = user_data.get('price')
    city = user_data.get('city', 'moskva')
    
    url = build_avito_url(query, price, city)
    
    global URL, PRICE, SEARCHING, SEARCH_QUERY, ACTIVE_SEARCHES
    URL = url
    PRICE = price
    SEARCH_QUERY = query
    SEARCHING = True
    
    ACTIVE_SEARCHES[message.chat.id] = {
        "query": query,
        "price": price,
        "city": city,
        "url": url,
        "active": True
    }
    
    await message.answer(
        f"✅ **Начинаю поиск!**\n\n"
        f"🔍 Запрос: {query}\n"
        f"💰 Цена до: {price} руб.\n"
        f"🏙 Город: {city}\n"
        f"⏱ Проверка каждую минуту",
        parse_mode="Markdown",
        reply_markup=get_main_keyboard()
    )
    await state.finish()
    
    asyncio.create_task(start_searching(message.chat.id))

async def start_searching(chat_id):
    global ACTIVE_SEARCHES
    
    while ACTIVE_SEARCHES.get(chat_id) and ACTIVE_SEARCHES[chat_id].get("active", True):
        search = ACTIVE_SEARCHES[chat_id]
        try:
            items = parser.get_data(search["url"], search["price"])
            if items:
                for item in items:
                    # Проверяем не отправляли ли уже
                    if not is_sent(item.get('url')):
                        # Сохраняем в БД
                        save_to_db(item.get('url'), item.get('price'), item.get('description')[:100])
                        
                        # AI анализ
                        ai_opinion = await analyze_with_ai(item.get('description'), item.get('price'))
                        
                        # Отправляем
                        msg = f"🔔 **Новое объявление!**\n\n"
                        msg += f"💰 **{item.get('price')} руб.**\n"
                        msg += f"📝 {item.get('description')}\n"
                        msg += f"🤖 {ai_opinion}\n"
                        
                        # Если есть картинка - шлем с фото
                        if item.get('img_url'):
                            try:
                                await bot.send_photo(
                                    chat_id=chat_id,
                                    photo=item.get('img_url'),
                                    caption=msg,
                                    parse_mode="Markdown",
                                    reply_markup=get_fav_keyboard(item.get('url'))
                                )
                            except:
                                await bot.send_message(
                                    chat_id=chat_id,
                                    text=msg + f"🔗 {item.get('url')}",
                                    parse_mode="Markdown",
                                    reply_markup=get_fav_keyboard(item.get('url'))
                                )
                        else:
                            await bot.send_message(
                                chat_id=chat_id,
                                text=msg + f"🔗 {item.get('url')}",
                                parse_mode="Markdown",
                                reply_markup=get_fav_keyboard(item.get('url'))
                            )
        except Exception as e:
            print(f"Ошибка в поиске: {e}")
        
        # Ждем
        for i in range(TIME * 60):
            if not ACTIVE_SEARCHES.get(chat_id):
                break
            await asyncio.sleep(1)

@dp.callback_query_handler(lambda c: c.data.startswith('fav_'))
async def add_to_favorites(callback_query: types.CallbackQuery):
    url = callback_query.data.replace('fav_', '')
    
    # Пробуем получить данные из сообщения
    text = callback_query.message.text or callback_query.message.caption or ""
    import re
    price_match = re.search(r'(\d+) руб', text)
    price = int(price_match.group(1)) if price_match else 0
    
    title_match = re.search(r'📝 (.+)', text)
    title = title_match.group(1)[:50] if title_match else "Без названия"
    
    if save_favorite(callback_query.from_user.id, url, price, title):
        await bot.answer_callback_query(callback_query.id, text="⭐ Добавлено в избранное!")
        try:
            await bot.edit_message_reply_markup(
                callback_query.from_user.id,
                callback_query.message.message_id,
                reply_markup=None
            )
        except:
            pass
    else:
        await bot.answer_callback_query(callback_query.id, text="❌ Ошибка")

@dp.message_handler(commands=['my_setting'])
async def my_setting(message: types.Message):
    if ACTIVE_SEARCHES.get(message.chat.id):
        s = ACTIVE_SEARCHES[message.chat.id]
        await message.answer(
            f"⚙️ **Текущий поиск:**\n"
            f"🔍 Ищем: {s['query']}\n"
            f"💰 Цена до: {s['price']} руб.\n"
            f"🏙 Город: {s['city']}",
            parse_mode="Markdown"
        )
    else:
        await message.answer("⚙️ Нет активного поиска")

@dp.message_handler()
async def handle_all_messages(message: types.Message):
    if message.text in ["🔍 Новый поиск", "📊 Статистика", "⭐ Избранное", "🛑 Стоп", "⏰ Уведомления", "❓ Помощь"]:
        return
    
    if ACTIVE_SEARCHES.get(message.chat.id):
        await message.answer("🔍 Я сейчас ищу. Нажми /stop если хочешь поговорить")
        return
    
    await message.answer_chat_action("typing")
    
    try:
        async with aiohttp.ClientSession() as session:
            headers = {
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type": "application/json"
            }
            data = {
                "model": AI_MODEL,
                "messages": [
                    {"role": "system", "content": "Ты дружелюбный помощник. Отвечай кратко и по-русски."},
                    {"role": "user", "content": message.text}
                ],
                "max_tokens": 300
            }
            
            async with session.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=data) as response:
                if response.status == 200:
                    result = await response.json()
                    answer = result["choices"][0]["message"]["content"]
                    await message.answer(answer, reply_markup=get_main_keyboard())
                else:
                    await message.answer("🤔 Я пока думаю... Попробуй позже", reply_markup=get_main_keyboard())
    except Exception as e:
        await message.answer("🤔 Ошибка связи с AI", reply_markup=get_main_keyboard())

if __name__ == '__main__':
    # Загружаем настройки
    load_notif_settings()
    
    # Запускаем планировщик
    scheduler.start()
    print("⏰ Планировщик уведомлений запущен")
    
    print("🚀 МЕГА-БОТ v3.0 ЗАПУЩЕН!")
    print("📦 База данных: avito_bot.db")
    print("🤖 AI подключен")
    print("⭐ Избранное работает")
    print("⏰ Уведомления активны")
    
    executor.start_polling(dp, skip_updates=True)