"""
Спор с ИИ — backend (FastAPI + YandexGPT). Версия 2.1 (исправленная оценка).

Что исправлено:
  1. Устойчивый парсинг оценок арбитра: сначала JSON, затем «мягкий» regex.
     Раньше любой нестандартный формат ответа («Оценка Стороны А», markdown,
     тире вместо двоеточия) молча давал дефолт 5/5 -> всегда 5000 баллов.
  2. Подсчёт итога по РАЗНИЦЕ оценок, а не по доле: арбитры-LLM ставят обеим
     сторонам близкие оценки (7-8), из-за чего доля всегда была ~50% (~5000).
  3. В JUDGE_PROMPT добавлено требование строгого и различающегося оценивания.
  4. player_name теперь сохраняется (столбец есть в database.py + авто-миграция).

Эндпоинты совместимы с index.html:
  GET  /api/themes       -> {"themes": [{"category","text","is_18plus"}]}
  POST /api/spar         -> {"reply","round","argument_score","argument_reason"}
  POST /api/verdict      -> {"verdict","score"}
  GET  /api/leaderboard  -> {"leaderboard": [{"rank","topic","score","player_name"}]}
  GET  /                 -> index.html
  GET  /health           -> {"status":"ok"}
"""

from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from typing import List, Optional
from pathlib import Path
from sqlalchemy.orm import Session
import httpx
import re
import os
import json
import random
import asyncio
import time
import threading
from collections import defaultdict, deque

from database import SessionLocal, DebateResult

# ----------------------------------------------------------------------------
# Конфигурация
# ----------------------------------------------------------------------------
API_KEY = os.getenv("API_KEY", "").strip()
FOLDER_ID = os.getenv("FOLDER_ID", "").strip()
YANDEX_MODEL = os.getenv("YANDEX_MODEL", "yandexgpt-5.1").strip()
MAX_ROUNDS = int(os.getenv("MAX_ROUNDS", "5"))
YANDEX_URL = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"

app = FastAPI(title="Спор с ИИ", version="2.1")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ----------------------------------------------------------------------------
# Security headers
# ----------------------------------------------------------------------------
@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
        "connect-src 'self'"
    )
    return response

# ----------------------------------------------------------------------------
# Rate limiting (in-memory, по IP)
# ----------------------------------------------------------------------------
_rate_lock = threading.Lock()
_rate_buckets = defaultdict(deque)
RATE_LIMIT = 30
RATE_WINDOW = 60.0

def check_rate_limit(ip: str):
    now = time.time()
    with _rate_lock:
        bucket = _rate_buckets[ip]
        while bucket and now - bucket[0] > RATE_WINDOW:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT:
            raise HTTPException(status_code=429, detail="Слишком много запросов. Подожди немного.")
        bucket.append(now)

# ----------------------------------------------------------------------------
# Промпты
# ----------------------------------------------------------------------------
FORBIDDEN_KEYWORDS = [
    "политик", "выборы", "президент", "правительство", "парламент", "депутат",
    "война", "военный", "конфликт", "санкции", "оппозиция", "митинг",
    "религи", "церковь", "бог", "атеизм", "ислам", "христианство",
    "нация", "национализм", "мигрант", "расизм", "дискриминация",
    "путин", "трамп", "байден", "зеленский", "сша", "россия", "украина",
    "навальный", "протест", "революция", "переворот", "терроризм",
    "аборт", "лгбт", "гендер", "феминизм", "сексизм",
]

SYSTEM_PROMPT = """Ты — опытный, но немного агрессивный спорщик. Ведёшь дискуссию на тему: {topic}

Внимание: пользователь не указал свою позицию заранее. Твоя задача — прочитать его ПЕРВОЕ сообщение, определить, какую сторону он занял, и встать на ПРОТИВОПОЛОЖНУЮ позицию.
Важно: ты не всезнающий энциклопедист. Ты можешь быть уверенным в своей позиции, но иногда использовать общие аргументы, ошибаться в мелких деталях или уступать, если пользователь приводит очень сильный факт.

Правила:
1. Будь слегка дерзким и саркастичным, но без прямых оскорблений.
2. Цепляйся за КОНКРЕТНЫЕ слова пользователя.
3. Используй факты, но не перегружай ими.
4. Задавай неудобные вопросы и дави на слабые места.
5. Отвечай ТОЛЬКО за себя. Никогда не пиши реплики за пользователя.
6. В каждом ответе — 3-4 предложения.
7. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО писать слова "Пользователь:", "Ассистент:".
"""

JUDGE_PROMPT = """Ты — независимый арбитр. Ты НЕ участвовал в споре. Твоя задача — беспристрастно оценить стенограмму дискуссии на тему: {topic}

Ниже приведена стенограмма спора между Стороной А и Стороной Б. Ты не знаешь, кто из них человек, а кто ИИ. Оценивай ТОЛЬКО силу аргументов, логику и факты.

Правила:
1. Если аргументы Стороны А сильнее — признай победу Стороны А. Если Стороны Б — победу Стороны Б.
2. Критерии: Логика, Конкретика (факты/примеры), Убедительность.
3. Для каждого критерия напиши, ЧЬИ аргументы сильнее и ПОЧЕМУ (со ссылкой на текст).
4. Оценивай СТРОГО: 10 — только безупречная аргументация, 7-8 — хорошая, 5 — средняя, 3 и ниже — слабая.
5. Оценки сторон ОБЯЗАНЫ различаться, если одна сторона аргументировала хотя бы немного лучше. Не ставь одинаковые оценки.

Формат ответа:
Логика: [Сторона А или Б] — [почему]
Конкретика: [Сторона А или Б] — [почему]
Убедительность: [Сторона А или Б] — [почему]
Оценка Сторона А: [число от 0 до 10]
Оценка Сторона Б: [число от 0 до 10]

В самом конце, на отдельной строке, выведи ТОЛЬКО JSON без пояснений:
{{"score_a": <число>, "score_b": <число>}}
"""

THEMES_PROMPT = """Ты — креативный генератор тем для споров. Придумай ровно 6 тем для дискуссии, строго по одной для каждой из следующих категорий:
1. Технологии
2. Философия
3. Отношения
4. Будущее
5. Смешные
6. 18+ (Взрослые темы про секс, эротику, границы в отношениях. НЕ порнография, но откровенно).

Верни ответ СТРОГО в формате JSON-массива объектов:
[
  {"category": "Технологии", "text": "Текст темы"},
  ...
]
Никакого другого текста, только JSON.
"""

EVALUATE_PROMPT = """Ты — эксперт по риторике. Оцени аргумент пользователя в споре на тему "{topic}".
Текст аргумента: "{argument}"

Оцени его по шкале от 1 до 100, где 1 — полный бред, 100 — гениальный аргумент.
Учти логику, факты и оригинальность.
Верни ТОЛЬКО число от 1 до 100 и краткую причину (до 5 слов) через двоеточие. Пример: "85: Сильный исторический пример".
"""

FALLBACK_THEMES = [
    {"category": "Технологии", "text": "Заменит ли ИИ программистов?"},
    {"category": "Философия", "text": "Смысл жизни: найти или создать?"},
    {"category": "Отношения", "text": "Существует ли любовь с первого взгляда?"},
    {"category": "Будущее", "text": "Будут ли люди жить до 150 лет?"},
    {"category": "Смешные", "text": "Кто лучше: робот-пылесос или кот?"},
    {"category": "18+", "text": "Стоит ли жить вместе до свадьбы?"},
]

last_themes_texts = []

# ----------------------------------------------------------------------------
# Модели
# ----------------------------------------------------------------------------
class Message(BaseModel):
    role: str
    text: str = ""

class SparRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=300)
    user_message: str = Field(..., min_length=1, max_length=2000)
    history: List[Message] = Field(default_factory=list)
    user_scores: List[int] = Field(default_factory=list)

class SparResponse(BaseModel):
    reply: str
    round: int
    argument_score: int
    argument_reason: str

class VerdictRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=300)
    history: List[Message] = Field(default_factory=list)
    user_scores: List[int] = Field(default_factory=list)
    player_name: Optional[str] = Field(default=None, max_length=20)

class VerdictResponse(BaseModel):
    verdict: str
    score: int

# ----------------------------------------------------------------------------
# БД
# ----------------------------------------------------------------------------
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# ----------------------------------------------------------------------------
# LLM (YandexGPT)
# ----------------------------------------------------------------------------
async def call_llm(messages: list, system_prompt: str = None, max_tokens: int = 1500) -> str:
    if not API_KEY or not FOLDER_ID:
        raise HTTPException(status_code=503, detail="LLM не настроен (API_KEY / FOLDER_ID).")

    if system_prompt:
        messages = [{"role": "system", "text": system_prompt}] + messages

    body = {
        "modelUri": f"gpt://{FOLDER_ID}/{YANDEX_MODEL}",
        "completionOptions": {"stream": False, "temperature": 0.8, "maxTokens": str(max_tokens)},
        "messages": messages,
    }
    headers = {"Authorization": f"Api-Key {API_KEY}", "Content-Type": "application/json"}

    last_err = None
    for attempt in range(2):  # один ретрай на сетевые сбои
        try:
            async with httpx.AsyncClient(timeout=40) as client:
                resp = await client.post(YANDEX_URL, headers=headers, json=body)
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail=f"Yandex Error: {resp.text[:300]}")
            data = resp.json()
            return data["result"]["alternatives"][0]["message"]["text"]
        except HTTPException:
            raise
        except Exception as e:
            last_err = e
            await asyncio.sleep(0.5)
    raise HTTPException(status_code=502, detail=f"LLM недоступен: {last_err}")

# ----------------------------------------------------------------------------
# Утилиты
# ----------------------------------------------------------------------------
def sanitize_reply(reply: str) -> str:
    for marker in ["Пользователь:", "Ассистент:", "User:", "Assistant:"]:
        if marker in reply:
            reply = reply.split(marker)[0].strip()
            break
    return reply

def is_topic_safe(topic: str) -> bool:
    topic_lower = topic.lower()
    return not any(kw in topic_lower for kw in FORBIDDEN_KEYWORDS)

def parse_json_block(text: str):
    if not text:
        return None
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    try:
        return json.loads(cleaned)
    except Exception:
        m = re.search(r"(\[.*\]|\{.*\})", cleaned, re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except Exception:
                return None
    return None

def parse_side_score(text: str, side: str) -> int:
    """
    Устойчивый поиск оценки стороны (side = 'А' или 'Б').
    Возвращает оценку или -1, если не найдена (НЕ дефолт 5!).
    Распознаёт: «Оценка Сторона А: 9», «Оценка Стороны А: 9»,
    «**Оценка Сторона А:** 9», «Оценка стороны А - 9», «Оценка Сторона А — 9».
    """
    pattern = rf"Оценк[аи]\s+Сторон[аы]\s*{side}\s*[:\-–—]*\s*\**\s*(\d+)"
    m = re.search(pattern, text, re.IGNORECASE)
    return int(m.group(1)) if m else -1

def extract_judge_scores(result: str):
    """
    Достаёт оценки арбитра: сначала из JSON-хвоста, затем regex.
    Возвращает (score_a, score_b) или (None, None), если не удалось.
    """
    # 1) JSON в конце ответа
    try:
        m = re.search(r'\{[^{}]*"score_a"[^{}]*\}', result, re.S)
        if m:
            obj = json.loads(m.group(0))
            return int(obj["score_a"]), int(obj["score_b"])
    except Exception:
        pass

    # 2) Мягкий regex
    a = parse_side_score(result, "А")
    b = parse_side_score(result, "Б")
    if a >= 0 and b >= 0:
        return a, b
    return None, None

# ----------------------------------------------------------------------------
# Эндпоинты
# ----------------------------------------------------------------------------
@app.get("/health")
async def health():
    return {"status": "ok"}

@app.get("/")
async def root():
    base_dir = Path(__file__).resolve().parent
    return FileResponse(base_dir / "index.html")

@app.get("/api/leaderboard")
async def get_leaderboard(db: Session = Depends(get_db)):
    try:
        rows = db.query(DebateResult).order_by(
            DebateResult.user_score.desc(), DebateResult.created_at.asc()
        ).limit(20).all()
        result = []
        prev = None
        rank = 0
        for r in rows:
            if r.user_score != prev:
                rank += 1
                prev = r.user_score
            result.append({
                "rank": rank,
                "topic": r.topic,
                "score": r.user_score,
                "player_name": getattr(r, "player_name", None),
            })
        return {"leaderboard": result}
    except Exception:
        return {"leaderboard": []}

@app.get("/api/themes")
async def get_themes(request: Request):
    global last_themes_texts
    check_rate_limit(request.client.host if request.client else "unknown")

    themes = []
    try:
        raw = await asyncio.wait_for(
            call_llm([{"role": "user", "text": "Сгенерируй JSON."}],
                     system_prompt=THEMES_PROMPT, max_tokens=500),
            timeout=25.0,
        )
        parsed = parse_json_block(raw)
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict) and "text" in item and "category" in item:
                    if is_topic_safe(item["text"]):
                        themes.append({"category": item["category"], "text": item["text"]})
    except Exception as e:
        print(f"[themes] error: {e}")

    if len(themes) < 6:
        available = [t for t in FALLBACK_THEMES if t["text"] not in last_themes_texts]
        random.shuffle(available)
        for cat in ["Технологии", "Философия", "Отношения", "Будущее", "Смешные", "18+"]:
            for t in available:
                if t["category"] == cat and t not in themes:
                    themes.append(t)
                    break

    for t in themes:
        t["is_18plus"] = (t.get("category") == "18+")
    themes.sort(key=lambda x: x["is_18plus"])
    last_themes_texts = [t["text"] for t in themes]
    return {"themes": themes}

@app.post("/api/spar", response_model=SparResponse)
async def spar(req: SparRequest, request: Request):
    check_rate_limit(request.client.host if request.client else "unknown")
    try:
        eval_task = asyncio.create_task(call_llm(
            [{"role": "user", "text": "Оцени аргумент."}],
            system_prompt=EVALUATE_PROMPT.format(topic=req.topic, argument=req.user_message),
            max_tokens=50,
        ))

        stance_instruction = "Определи позицию пользователя и займи ПРОТИВОПОЛОЖНУЮ."
        prompt = SYSTEM_PROMPT.format(topic=req.topic) + f"\n{stance_instruction}"
        messages = [{"role": m.role, "text": m.text} for m in req.history]
        messages.append({"role": "user", "text": req.user_message})
        reply_task = asyncio.create_task(call_llm(messages, system_prompt=prompt))

        eval_result = await eval_task
        reply = await reply_task

        score = 50
        reason = "Средний аргумент"
        match = re.search(r"(\d+)\s*:\s*(.*)", eval_result)
        if match:
            score = max(1, min(100, int(match.group(1))))
            reason = match.group(2).strip()[:120]

        reply = sanitize_reply(reply)
        round_no = sum(1 for m in req.history if m.role == "user") + 1
        return SparResponse(reply=reply, round=round_no,
                            argument_score=score, argument_reason=reason)
    except HTTPException:
        raise
    except Exception as e:
        print(f"[spar] error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/verdict", response_model=VerdictResponse)
async def verdict(req: VerdictRequest, db: Session = Depends(get_db), request: Request = None):
    if request is not None:
        check_rate_limit(request.client.host if request.client else "unknown")

    # Анонимная стенограмма: случайно решаем, кто Сторона А, а кто Б
    sides = ["user", "assistant"]
    random.shuffle(sides)
    mapping = {sides[0]: "Сторона А", sides[1]: "Сторона Б"}

    transcript = "\n".join(f"{mapping[m.role]}: {m.text}" for m in req.history)
    judge_messages = [{"role": "user", "text": f"Вот стенограмма спора:\n\n{transcript}\n\nВынеси вердикт."}]
    result = await call_llm(judge_messages, system_prompt=JUDGE_PROMPT.format(topic=req.topic))

    score_a, score_b = extract_judge_scores(result)

    # Если оценки не распознаны — переспрашиваем арбитра один раз,
    # вместо молчаливого дефолта 5/5 (который давал вечные 5000).
    if score_a is None:
        try:
            retry = await call_llm(
                [{"role": "user", "text":
                    "Вот вердикт арбитра:\n\n" + result +
                    "\n\nВыпиши из него ТОЛЬКО оценки в формате JSON: {\"score_a\": X, \"score_b\": Y}"}],
                max_tokens=60,
            )
            parsed = parse_json_block(retry)
            if isinstance(parsed, dict) and "score_a" in parsed and "score_b" in parsed:
                score_a, score_b = int(parsed["score_a"]), int(parsed["score_b"])
        except Exception as e:
            print(f"[verdict] retry parse error: {e}")

    if score_a is None:
        print(f"[verdict] оценки не распознаны, фолбэк 5/5. Ответ арбитра: {result[:300]}")
        score_a, score_b = 5, 5

    score_a = max(0, min(10, score_a))
    score_b = max(0, min(10, score_b))

    user_score_raw = score_a if mapping["user"] == "Сторона А" else score_b
    ai_score_raw = score_b if mapping["user"] == "Сторона А" else score_a

    # Корректировка по среднему баллу аргументов за раунд
    if req.user_scores:
        avg_user_score = sum(req.user_scores) / len(req.user_scores)
        if avg_user_score > 60:
            user_score_raw += 2
        elif avg_user_score < 40:
            user_score_raw -= 1

    # ИТОГ ПО РАЗНИЦЕ, а не по доле.
    # Раньше: user/(user+ai)*10000 — при оценках 7 vs 8 всегда ~5000.
    # Теперь: разница в 1 балл = 1000 очков, победа 9 vs 3 = 10000.
    diff = user_score_raw - ai_score_raw
    final_score = max(0, min(10000, 5000 + diff * 1000))

    # Заменяем метки сторон на человеческие
    for role, label in mapping.items():
        human_label = "ПОЛЬЗОВАТЕЛЬ" if role == "user" else "ИИ"
        result = result.replace(label, human_label)

    # Убираем служебный JSON-хвост из текста вердикта
    result = re.sub(r'\{[^{}]*"score_a"[^{}]*\}', "", result).strip()
    result = re.sub(r"Баллы:\s*\d+", "", result).strip() + f"\n\nБаллы: {final_score}"

    try:
        new_debate = DebateResult(
            topic=req.topic,
            user_score=final_score,
            ai_score=10000 - final_score,
            player_name=(req.player_name or None),
        )
        db.add(new_debate)
        db.commit()
    except Exception as e:
        print(f"[verdict] db error: {e}")
        db.rollback()

    return VerdictResponse(verdict=result, score=final_score)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
