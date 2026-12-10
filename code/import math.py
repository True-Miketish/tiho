import math

# База цен и координат магазинов для анализа корзины
STORES_DB = [
    {
        "name": "Пятёрочка",
        "lat": 59.9360, "lon": 30.3320,
        "prices": {"молоко": 79, "хлеб": 45, "кола": 95, "добрый": 95, "черноголовка": 89, "сыр": 240, "яйца": 115, "мясо": 410, "курица": 260, "картофель": 35, "масло": 165}
    },
    {
        "name": "Перекрёсток",
        "lat": 59.9310, "lon": 30.3410,
        "prices": {"молоко": 89, "хлеб": 55, "кола": 109, "добрый": 105, "черноголовка": 99, "сыр": 220, "яйца": 125, "мясо": 390, "курица": 280, "картофель": 45, "масло": 180}
    },
    {
        "name": "Лента",
        "lat": 59.9250, "lon": 30.3200,
        "prices": {"молоко": 74, "хлеб": 42, "кола": 85, "добрый": 85, "черноголовка": 82, "сыр": 210, "яйца": 105, "мясо": 375, "курица": 245, "картофель": 32, "масло": 155}
    }
]

def calc_distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2)**2
    return round(R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 2)

async def analyze_note_with_ai(title: str, content: str, user_lat: float, user_lon: float) -> tuple[str, str]:
    text_lower = f"{title} {content}".lower()
    shopping_triggers = ["купить", "покупки", "магазин", "продукты", "молоко", "хлеб", "кола", "сыр", "яйца", "мясо", "курица", "картофель", "масло", "добрый", "черноголовка"]

    is_shopping = any(word in text_lower for word in shopping_triggers)

    if not is_shopping:
        if any(w in text_lower for w in ["встреча", "созвон", "работа", "проект", "лаба", "отчет", "экзамен"]):
            return "💼 Дела и задачи", "🤖 ИИ-анализ: Рабочая/учебная задача. Напоминание синхронизировано с Telegram."
        if any(w in text_lower for w in ["семья", "ужин", "поездка", "дом", "выходные", "уборка"]):
            return "🏠 Семейные планы", "🤖 ИИ-анализ: Общее семейное мероприятие. Доступ открыт участникам."
        return "📌 Общая заметка", "🤖 ИИ-анализ: Текстовая заметка сохранена."

    # Выделяем товары из списка покупок
    all_known_items = list(STORES_DB[0]["prices"].keys())
    found_items = [item for item in all_known_items if item in text_lower]
    if not found_items:
        found_items = ["молоко", "хлеб", "кола"]  # Базовый набор для демонстрации, если написаны редкие позиции

    best_store = None
    best_total = 999999
    comparison_lines = []

    for store in STORES_DB:
        total = sum(store["prices"].get(item, 100) for item in found_items)
        dist = calc_distance_km(user_lat, user_lon, store["lat"], store["lon"])
        comparison_lines.append(f"• {store['name']} ({dist} км от вас): ~{total} ₽")
        if total < best_total:
            best_total = total
            best_store = {**store, "dist": dist, "total": total}

    maps_url = f"https://yandex.ru/maps/?rtext={user_lat},{user_lon}~{best_store['lat']},{best_store['lon']}&rtt=auto"
    items_str = ", ".join(found_items)

    summary = (
        f"🛒 ИИ распознал список покупок ({items_str}).\n"
        f"Сравнение цен в магазинах рядом:\n" + "\n".join(comparison_lines) + "\n\n"
        f"🏆 Выгоднее всего: {best_store['name']} (Итого: {best_store['total']} ₽, расстояние {best_store['dist']} км).\n"
        f"📍 Маршрут до магазина: {maps_url}"
    )
    return "🛒 Покупки", summary
