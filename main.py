from fastapi import FastAPI, HTTPException, Depends, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import List
from pathlib import Path
from sqlalchemy.orm import Session
import httpx
import re
import os
import sys
import io
import logging
import random
import asyncio

from database import SessionLocal, DebateResult

logger = logging.getLogger("uvicorn.error")

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

API_KEY = os.getenv("API_KEY")
FOLDER_ID = os.getenv("FOLDER_ID")

MAX_ROUNDS = 5

FORBIDDEN_KEYWORDS = [
    "политик", "выборы", "президент", "правительство", "парламент", "депутат", 
    "война", "военный", "конфликт", "санкции", "оппозиция", "митинг", 
    "религи", "церковь", "бог", "атеизм", "ислам", "христианство",
    "нация", "национализм", "мигрант", "расизм", "дискриминация",
    "путин", "трамп", "байден", "зеленский", "сша", "россия", "украина",
    "навальный", "протест", "революция", "переворот", "терроризм",
    "аборт", "лгбт", "гендер", "феминизм", "сексизм"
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

Правила:
1. Оценивай АРГУМЕНТЫ, а не роли. Если аргументы пользователя сильнее — признай его победу.
2. Критерии: Логика, Конкретика, Убедительность, Юмор.
3. Для каждого критерия напиши, ЧЬИ аргументы сильнее и ПОЧЕМУ.
4. В конце поставь ОЦЕНКИ от 0 до 10 для каждой стороны.
Формат: Логика: [кто] - [почему]... Оценка Пользователь: [число], Оценка ИИ: [число]
"""

THEMES_PROMPT = """Ты — креативный генератор тем для споров. Придумай ровно 6 тем для дискуссии, строго по одной для каждой из следующих категорий:
1. Технологии (про ИИ, гаджеты, интернет)
2. Философия (про смысл жизни, мораль, сознание)
3. Отношения (про любовь, дружбу, брак)
4. Будущее (про колонизацию, роботов, долголетие)
5. Смешные (нелепые, смешные ситуации)
6. 18+ (Взрослые темы про секс, эротику, границы в отношениях, интимные предпочтения. НЕ порнография, но откровенно и для взрослых).

Верни ответ СТРОГО в формате JSON-массива объектов:
[
  {"category": "Технологии", "text": "Текст темы"},
  {"category": "Философия", "text": "Текст темы"},
  {"category": "Отношения", "text": "Текст темы"},
  {"category": "Будущее", "text": "Текст темы"},
  {"category": "Смешные", "text": "Текст темы"},
  {"category": "18+", "text": "Текст темы"}
]
Никакого другого текста, только JSON.
"""

EVALUATE_PROMPT = """Ты — эксперт по риторике. Оцени аргумент пользователя в споре на тему "{topic}".
Текст аргумента: "{argument}"

Оцени его по шкале от 1 до 100, где 1 — полный бред, 100 — гениальный аргумент.
Учти логику, факты и оригинальность.
Верни ТОЛЬКО число от 1 до 100 и краткую причину (до 5 слов) через двоеточие. Пример: "85: Сильный исторический пример".
"""

# Запасные темы с жесткой привязкой к категориям
FALLBACK_THEMES = [
    {"category": "Технологии", "text": "Заменит ли ИИ программистов?"},
    {"category": "Философия", "text": "Смысл жизни: найти или создать?"},
    {"category": "Отношения", "text": "Существует ли любовь с первого взгляда?"},
    {"category": "Будущее", "text": "Будут ли люди жить до 150 лет?"},
    {"category": "Смешные", "text": "Кто лучше: робот-пылесос или кот?"},
    {"category": "18+", "text": "Стоит ли жить вместе до свадьбы?"},
    {"category": "Технологии", "text": "Опасен ли TikTok для психики?"},
    {"category": "Философия", "text": "Свобода воли: иллюзия или реальность?"},
    {"category": "Отношения", "text": "Можно ли остаться друзьями после расставания?"},
    {"category": "Будущее", "text": "Колонизация Марса: нужно ли это?"},
    {"category": "Смешные", "text": "Можно ли считать пиццу бутербродом?"},
    {"category": "18+", "text": "Кто должен платить на первом свидании?"},
    {"category": "Технологии", "text": "Нужны ли права роботам?"},
    {"category": "Философия", "text": "Может ли добро существовать без зла?"},
    {"category": "Отношения", "text": "Ревность: любовь или собственничество?"},
    {"category": "Будущее", "text": "Перейдем ли мы на цифровые деньги?"},
    {"category": "Смешные", "text": "Есть ли жизнь после сериала?"},
    {"category": "18+", "text": "Что важнее в отношениях: страсть или стабильность?"}
]

# Глобальная переменная для хранения последних тем (чтобы не повторяться)
last_themes_texts = []

class Message(BaseModel):
    role: str
    text: str

class SparRequest(BaseModel):
    topic: str
    user_message: str
    history: List[Message] = []

class SparResponse(BaseModel):
    reply: str
    round: int
    argument_score: int
    argument_reason: str

class VerdictRequest(BaseModel):
    topic: str
    history: List[Message]

class VerdictResponse(BaseModel):
    verdict: str


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


async def call_llm(messages: list, system_prompt: str = None, max_tokens: int = 1500) -> str:
    url = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"
    headers = {"Authorization": f"Api-Key {API_KEY}", "Content-Type": "application/json"}
    if system_prompt:
        messages = [{"role": "system", "text": system_prompt}] + messages
    body = {
        "modelUri": f"gpt://{FOLDER_ID}/yandexgpt-5.1", 
        "completionOptions": {"stream": False, "temperature": 0.95, "maxTokens": str(max_tokens)},
        "messages": messages,
    }
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(url, headers=headers, json=body)
        if resp.status_code != 200:
            raise HTTPException(status_code=500, detail=f"Yandex Error: {resp.text}")
        data = resp.json()
        return data["result"]["alternatives"][0]["message"]["text"]


def sanitize_reply(reply: str) -> str:
    for marker in ["Пользователь:", "Ассистент:", "User:", "Assistant:"]:
        if marker in reply:
            reply = reply.split(marker)[0].strip()
            break
    return reply

def is_topic_safe(topic: str) -> bool:
    topic_lower = topic.lower()
    for keyword in FORBIDDEN_KEYWORDS:
        if keyword in topic_lower:
            return False
    return True


@app.get("/")
async def root():
    base_dir = Path(__file__).resolve().parent
    return FileResponse(base_dir / "index.html")


@app.get("/api/leaderboard")
async def get_leaderboard(db: Session = Depends(get_db)):
    try:
        top_results = db.query(DebateResult).order_by(DebateResult.user_score.desc()).limit(10).all()
        return {"leaderboard": [{"rank": i+1, "topic": r.topic, "score": r.user_score} for i, r in enumerate(top_results)]}
    except Exception:
        return {"leaderboard": []}


@app.get("/api/themes")
async def get_themes(request: Request, response: Response):
    global last_themes_texts
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"

    themes = []
    
    try:
        # Просим ИИ сгенерировать JSON
        task = asyncio.create_task(call_llm(
            [{"role": "user", "text": "Сгенерируй темы в формате JSON."}], 
            system_prompt=THEMES_PROMPT, 
            max_tokens=500
        ))
        response_ai = await asyncio.wait_for(task, timeout=20.0) # Увеличили таймаут
        
        # Чистим от возможных markdown-тегов
        response_ai = re.sub(r'```json|```', '', response_ai).strip()
        
        # Парсим JSON
        import json
        try:
            parsed = json.loads(response_ai)
            for item in parsed:
                if "text" in item and "category" in item:
                    if is_topic_safe(item["text"]):
                        themes.append(item)
        except json.JSONDecodeError:
            logger.error(f"Не удалось распарсить JSON: {response_ai}")
            
    except Exception as e:
        logger.error(f"ИИ упал: {e}. Берем из списка.")
    
    # Если ИИ не справился, берем из запасного списка
    if len(themes) < 6:
        logger.info("Используем запасной список.")
        # Фильтруем те, что уже были
        available = [t for t in FALLBACK_THEMES if t["text"] not in last_themes_texts]
        random.shuffle(available)
        
        for cat in ["Технологии", "Философия", "Отношения", "Будущее", "Смешные", "18+"]:
            for t in available:
                if t["category"] == cat and t not in themes:
                    themes.append(t)
                    break

    # Принудительно ставим 18+ на последнее место и добавляем флаг
    for t in themes:
        t["is_18plus"] = (t.get("category") == "18+")
    
    # Сортируем: 18+ в конец
    themes.sort(key=lambda x: x["is_18plus"])
    
    # Запоминаем сгенерированные темы
    last_themes_texts = [t["text"] for t in themes]
    
    return {"themes": themes}


@app.post("/api/spar", response_model=SparResponse)
async def spar(req: SparRequest):
    try:
        eval_task = asyncio.create_task(call_llm(
            [{"role": "user", "text": "Оцени аргумент."}], 
            system_prompt=EVALUATE_PROMPT.format(topic=req.topic, argument=req.user_message),
            max_tokens=50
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
        match = re.search(r'(\d+):\s*(.*)', eval_result)
        if match:
            score = int(match.group(1))
            reason = match.group(2).strip()

        reply = sanitize_reply(reply)
        return SparResponse(reply=reply, round=len(req.history) // 2 + 1, argument_score=score, argument_reason=reason)
    except Exception as e:
        logger.error(f"ОШИБКА В SPAR: {repr(e)}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/verdict", response_model=VerdictResponse)
async def verdict(req: VerdictRequest, db: Session = Depends(get_db)):
    transcript = "\n".join(f"{'ПОЛЬЗОВАТЕЛЬ' if m.role == 'user' else 'ИИ'}: {m.text}" for m in req.history)
    judge_messages = [{"role": "user", "text": f"Вот стенограмма спора:\n\n{transcript}\n\nВынеси вердикт."}]
    result = await call_llm(judge_messages, system_prompt=JUDGE_PROMPT.format(topic=req.topic))

    user_score_match = re.search(r"Оценка Пользователь:\s*(\d+)", result)
    ai_score_match = re.search(r"Оценка ИИ:\s*(\d+)", result)
    user_score = int(user_score_match.group(1)) if user_score_match else 5
    ai_score = int(ai_score_match.group(1)) if ai_score_match else 5

    total_score = user_score + ai_score
    final_score = round((user_score / total_score) * 10000) if total_score > 0 else 5000

    result = re.sub(r"Баллы:\s*\d+", "", result).strip() + f"\n\nБаллы: {final_score}"

    try:
        new_debate = DebateResult(topic=req.topic, user_score=final_score, ai_score=10000 - final_score)
        db.add(new_debate)
        db.commit()
    except Exception as e:
        logger.error(f"Ошибка БД: {e}")
        db.rollback()

    return VerdictResponse(verdict=result)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
