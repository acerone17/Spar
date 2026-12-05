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
1. Технологии
2. Философия
3. Отношения
4. Будущее
5. Смешные
6. 18+ (Взрослые темы про секс, эротику, границы в отношениях, интимные предпочтения. НЕ порнография, но откровенно и для взрослых).

Верни ответ СТРОГО в формате: "Категория: Тема". Каждая тема с новой строки. Темы короткие (до 12 слов).
"""

EVALUATE_PROMPT = """Ты — эксперт по риторике. Оцени аргумент пользователя в споре на тему "{topic}".
Текст аргумента: "{argument}"

Оцени его по шкале от 1 до 100, где 1 — полный бред, 100 — гениальный аргумент.
Учти логику, факты и оригинальность.
Верни ТОЛЬКО число от 1 до 100 и краткую причину (до 5 слов) через двоеточие. Пример: "85: Сильный исторический пример".
"""

# Огромный запасной список
FALLBACK_THEMES = [
    "Смысл жизни: найти или создать самому?", "Свобода воли: иллюзия или реальность?",
    "Стоит ли знать дату своей смерти?", "Можно ли оправдать ложь во спасение?",
    "Любовь — это химия или магия?", "Быть добрым: сила или слабость?",
    "Если бы хомяки правили миром?", "Можно ли считать пиццу бутербродом?",
    "Смог бы ИИ заменить Деда Мороза?", "Кто лучше: робот-пылесос или кот?",
    "Заменит ли ИИ программистов?", "Криптовалюта: будущее или пузырь?",
    "Социальные сети: общение или зависимость?", "Смогут ли роботы заменить учителей?",
    "Удалённая работа: свобода или ловушка?", "Кто должен платить на первом свидании?",
    "Брак: пережиток прошлого или необходимость?", "Стоит ли тратить деньги на путешествия?",
    "Сон: роскошь или необходимость?", "Можно ли изменить характер человека?",
    "Что важнее: IQ или EQ?", "Зависит ли успех от удачи или от труда?",
    "Кто круче: Marvel или DC?", "Что важнее в кино: сюжет или спецэффекты?",
    "Спорт: здоровье или способ заработать?", "Киберспорт: это спорт или развлечение?",
    "Вегетарианство: польза или мода?", "Фастфуд: убивает или спасает?",
    "Стоит ли жить вместе до свадьбы?", "Можно ли иметь друзей противоположного пола после брака?",
    "Что важнее в отношениях: страсть или стабильность?", "Идеальное свидание: экстрим или ужин при свечах?",
    "Стоит ли рассказывать партнеру о прошлом?", "Романтические комедии: вредный или полезный жанр?"
]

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
        "completionOptions": {"stream": False, "temperature": 0.8, "maxTokens": str(max_tokens)},
        "messages": messages,
    }
    async with httpx.AsyncClient(timeout=25) as client:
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
    # Отключаем кэширование
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"

    themes = []
    
    # Перемешиваем запасной список в самом начале, чтобы даже при сбое ИИ темы были разные
    random.shuffle(FALLBACK_THEMES)

    try:
        task = asyncio.create_task(call_llm([{"role": "user", "text": "Придумай 6 тем."}], system_prompt=THEMES_PROMPT, max_tokens=350))
        response_ai = await asyncio.wait_for(task, timeout=12.0)
        
        for line in response_ai.strip().split('\n'):
            if ":" in line:
                theme_text = re.sub(r'^[\d\.\-\*\s"«»]+', '', line.split(":", 1)[1]).strip()
                theme_text = re.sub(r'["»]+$', '', theme_text).strip()
                if theme_text and 10 < len(theme_text) < 150 and is_topic_safe(theme_text):
                    themes.append(theme_text)
    except Exception as e:
        logger.error(f"ИИ упал: {e}. Берем из списка.")
    
    # Добиваем из запасного списка (он уже перемешан)
    for t in FALLBACK_THEMES:
        if len(themes) >= 6:
            break
        if t not in themes and is_topic_safe(t):
            themes.append(t)
    
    # Перемешиваем итоговый список
    random.shuffle(themes)
    
    return {"themes": themes[:6]}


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
