import os
import re
import json
import time
import asyncio
import logging
from urllib.parse import quote
from dotenv import load_dotenv

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

base_dir = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(base_dir, ".env"))
load_dotenv(os.path.join(base_dir, "2.env"))

GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY_TERMINAL") or "").strip()

gemini_client = None
if genai and GEMINI_API_KEY:
    try:
        gemini_client = genai.Client(api_key=GEMINI_API_KEY)
    except Exception as e:
        logging.error(f"Ошибка инициализации Gemini Client: {e}")

GEMINI_MODELS_CHAIN = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
]

_MODEL_COOLDOWN_UNTIL = {}


def guess_category_fast(title: str, content: str) -> str:
    return "⚡ Заметка"


def _extract_json(text: str) -> dict:
    if not text:
        raise ValueError("Empty AI response")
    clean = text.strip().replace("```json", "").replace("```", "").strip()
    clean = re.sub(r",\s*([\}\]])", r"\1", clean)
    try:
        return json.loads(clean)
    except Exception:
        m = re.search(r"\{.*\}", clean, re.DOTALL)
        if m:
            return json.loads(re.sub(r",\s*([\}\]])", r"\1", m.group(0)))
        raise


def build_yandex_map_url(query: str, lat: float | None = None, lon: float | None = None) -> str:
    encoded_q = quote(query.strip())
    if lat and lon:
        return f"https://yandex.ru/maps/?ll={lon:.5f},{lat:.5f}&z=14&text={encoded_q}"
    return f"https://yandex.ru/maps/?text={encoded_q}"


def build_web_search_url(query: str) -> str:
    return f"https://ya.ru/search/?text={quote(query.strip())}"


async def ask_gemini_json(prompt: str) -> dict | None:
    if not gemini_client or not types:
        return None

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        temperature=0.15
    )

    for model_name in GEMINI_MODELS_CHAIN:
        if time.time() < _MODEL_COOLDOWN_UNTIL.get(model_name, 0.0):
            continue
        try:
            response = await asyncio.wait_for(
                asyncio.to_thread(
                    gemini_client.models.generate_content,
                    model=model_name,
                    contents=prompt,
                    config=config
                ),
                timeout=20.0
            )
            if response and response.text:
                return _extract_json(response.text)
        except Exception as e:
            err_str = str(e)
            if any(code in err_str for code in ("429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE", "404", "NOT_FOUND")):
                _MODEL_COOLDOWN_UNTIL[model_name] = time.time() + 60.0
            else:
                logging.warning(f"Ошибка модели {model_name}: {e}")

    _MODEL_COOLDOWN_UNTIL.clear()
    return None


async def process_note_ai(
    title: str,
    content: str,
    user_prompt: str | None = None,
    lat: float | None = None,
    lon: float | None = None
) -> tuple[str, str | None, str]:
    """Возвращает (category, solution, suggested_priority)"""
    task_instruction = (
        user_prompt.strip()
        if (user_prompt and user_prompt.strip())
        else "Определи категорию и важность заметки. Если внутри есть явный вопрос или список для расчета — кратко выполни его, иначе оставь solution пустым."
    )

    prompt = f"""Ты — универсальный исполнитель прикладных задач.
Проанализируй заметку и задание пользователя, самостоятельно определи сферу задачи и выполни её максимально конкретно и полезно.
НЕ подставляй никаких городов, районов или локаций по умолчанию, если пользователь сам не указал их в заметке или задании.

ДАННЫЕ ЗАМЕТКИ:
Заголовок: {title}
Текст: {content}
ЗАДАНИЕ ПОЛЬЗОВАТЕЛЯ: {task_instruction}

ПРАВИЛА РАБОТЫ:
1. "category": Подбери подходящий эмодзи и короткое название категории (1-2 слова).
2. "priority": Оцени важность и срочность задачи по принципу светофора:
   - "high" — срочно, важно, дедлайн, здоровье, оплата, поломка, экзамен.
   - "medium" — обычные повседневные дела, покупки, планы на неделю.
   - "low" — идеи, развлечения, несрочные заметки, мысли.
3. "missing_location": true, если задание касается цен/магазинов/офлайн-мест в конкретном районе или городе, а район/город не указан ни в задании, ни в заметке. Иначе false.
4. "solution": Дай сухой прикладной ответ по сути задания без вступлений и без воды (переносы \n и буллиты •). Если "missing_location": true — напиши прямо и вежливо, что район/город не указан, поэтому точные местные цены и магазины не подобраны, и попроси указать район или город (при этом список покупок из запроса всё равно можно посчитать ориентировочно, если товары указаны). ЗАПРЕЩЕНО писать любые URL внутри "solution".
5. "map_queries": Массив из 1-3 точных запросов для карт, ТОЛЬКО если локация явно указана пользователем и нужны офлайн-места. Если локация не указана — верни [].
6. "web_queries": Массив из 1-2 поисковых запросов, только если нужен поиск в интернете. Если локация не указана и запрос привязан к локации — не выдумывай город, верни [].

Верни СТРОГО валидный JSON-объект:
{{
  "category": "Эмодзи Категория",
  "priority": "medium",
  "missing_location": false,
  "solution": "Готовое прикладное решение",
  "map_queries": [],
  "web_queries": []
}}"""

    data = await ask_gemini_json(prompt)
    if not data or not isinstance(data, dict):
        if not user_prompt or not user_prompt.strip():
            return "📝 Заметка", None, "medium"
        return "📝 Заметка", "⚠️ ИИ временно не ответил. Попробуй повторить запрос.", "medium"

    category = str(data.get("category") or "📝 Заметка").strip()
    priority = str(data.get("priority") or "medium").strip().lower()
    if priority not in ("high", "medium", "low"):
        priority = "medium"

    missing_loc = bool(data.get("missing_location", False))
    solution = str(data.get("solution") or "").strip()

    if not user_prompt and not solution:
        return category, None, priority

    solution = re.sub(r"#{1,6}\s*", "", solution)
    solution = re.sub(r"\*\*(.*?)\*\*", r"\1", solution).strip()

    links_block = []
    if not missing_loc:
        map_queries = data.get("map_queries") or []
        if isinstance(map_queries, list):
            for mq in map_queries[:3]:
                if isinstance(mq, str) and mq.strip():
                    url = build_yandex_map_url(mq.strip(), None, None)
                    links_block.append(f"📍 {mq.strip()}: {url}")

        web_queries = data.get("web_queries") or []
        if isinstance(web_queries, list):
            for wq in web_queries[:2]:
                if isinstance(wq, str) and wq.strip():
                    url = build_web_search_url(wq.strip())
                    links_block.append(f"🔎 {wq.strip()}: {url}")

    if links_block:
        solution = (solution + "\n\n" + "\n".join(links_block)).strip()

    return category, (solution if solution else None), priority
