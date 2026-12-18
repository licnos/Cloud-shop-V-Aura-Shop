import os
import asyncio
import logging
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

# --- НАСТРОЙКИ (токены НЕ хранятся в коде!) ---
BOT_TOKEN = os.environ.get("BOT_TOKEN")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")

if not BOT_TOKEN:
    logging.error("Ошибка: Переменная BOT_TOKEN не найдена! Проверьте настройки на Bothost.")
    exit(1)

# Инициализация бота и диспетчера
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# --- КЛАВИАТУРЫ ---
def get_main_keyboard():
    kb = [
        [InlineKeyboardButton(text="🛒 Открыть магазин", url="https://licnos.github.io/Cloud-shop-V-Aura-Shop/")],
        [InlineKeyboardButton(text="📦 Мои заказы", callback_data="my_orders")],
        [InlineKeyboardButton(text="💬 Поддержка", callback_data="support")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=kb)

# --- ОБРАБОТЧИКИ (HANDLERS) ---

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        f"Привет, {message.from_user.first_name}! 👋\n\n"
        "Я бот магазина Cloud Shop V Aura Shop.\n"
        "Выбирай, что хочешь сделать:",
        reply_markup=get_main_keyboard()
    )

@dp.callback_query(F.data == "my_orders")
async def process_my_orders(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.answer(
        "📦 Мои заказы\n\n"
        "Здесь будет список твоих заказов.\n"
        "(Функционал в разработке / данные берутся из orders.json)"
    )

@dp.callback_query(F.data == "support")
async def process_support(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.answer(
        "🆘 Поддержка\n\n"
        "Напиши свой вопрос сюда, администратор скоро ответит."
    )

# --- ЗАПУСК ---
async def main():
    logging.info("Бот запускается...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
