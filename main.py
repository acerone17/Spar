from fastapi import FastAPI, HTTPException, Depends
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
2. Критерии:
   (а) Логика — чьи доводы были последовательнее.
   (б) Конкретика/факты — кто привёл больше конкретных примеров.
   (в) Убедительность — чьи формулировки были ярче.
   (г) Юмор — кто использовал уместные шутки.
3. Для каждого критерия напиши, ЧЬИ аргументы сильнее и ПОЧЕМУ.
4. В конце поставь ОЦЕНКИ от 0 до 10 для каждой стороны.

Строго придерживайся формата:
Логика: [кто победил] — [почему]
Конкретика: [кто победил] — [почему]
Убедительность: [кто победил] — [почему]
Юмор: [кто победил] — [почему]
Оценка Пользователь: [число от 0 до 10]
Оценка ИИ: [число от 0 до 10]
Общий победитель: [имя]
"""

# Запасные темы по категориям
CATEGORY_THEMES = {
    "Технологии": [
        "Заменит ли ИИ программистов?", "Нужны ли права роботам?", 
        "Опасен ли TikTok для психики?", "Сможет ли ИИ создать шедевр?",
        "Нужен ли интернет вещей в доме?", "Криптовалюта: будущее или пузырь?"
    ],
    "Философия": [
        "Смысл жизни: найти или создать?", "Свобода воли: иллюзия или реальность?",
        "Что важнее: правда или комфорт?", "Может ли добро существовать без зла?",
        "Стоит ли знать дату своей смерти?", "Быть добрым: сила или слабость?"
    ],
    "Отношения": [
        "Существует ли любовь с первого взгляда?", "Дружба между мужчиной и женщиной возможна?",
        "Стоит ли прощать измену?", "Ревность: любовь или собственничество?",
        "Можно ли остаться друзьями после расставания?", "Как понять, что это настоящая любовь?"
    ],
    "Будущее": [
        "Колонизация Марса: нужно ли это?", "Будут ли люди жить до 150 лет?",
        "Смогут ли роботы заменить учителей?", "Что будет, если люди перестанут работать?",
        "Перейдем ли мы на цифровые деньги?", "Будут ли люди жить в виртуальной реальности?"
    ],
    "Смешные": [
        "Кто сильнее: слон или кит?", "Если бы хомяки правили миром?",
        "Можно ли считать пиццу бутербродом?", "Смог бы ИИ заменить Деда Мороза?",
        "Кто лучше: робот-пылесос или кот?", "Есть ли жизнь после сериала?"
    ],
    "18+": [
        "Стоит ли жить вместе до свадьбы?", "Кто должен платить на первом свидании?",
        "Можно ли иметь друзей противоположного пола после брака?", "Что важнее в отношениях: страсть или стабильность?",
        "Стоит ли рассказывать партнеру о прошлом?", "Идеальное свидание: экстрим или ужин при свечах?",
        "Нужно ли проверять телефон партнера?", "Идеальные отношения: страсть или дружба?"
    ]
}

THEMES_PROMPT = """Ты — креативный генератор тем для споров. Придумай ровно 6 тем для дискуссии, строго по одной для каждой из следующих категорий:

1. Технологии (про ИИ, гаджеты, интернет)
2. Философия (про смысл жизни, мораль, сознание)
3. Отношения (про любовь, дружбу, брак)
4. Будущее (про колонизацию, роботов, долголетие)
5. Смешные (нелепые, смешные ситуации)
6. 18+ (взрослые темы про отношения, границы, но БЕЗ пошлости и нарушений закона)

Правила:
1. Верни ответ СТРОГО в формате: "Категория: Тема". Каждая тема с новой строки.
2. Темы должны быть короткими (не более 12 слов) и неоднозначными.
3. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО: политика, религия, военные конфликты, национализм.
"""

class Message(BaseModel):
    role: str
    text: str

class SparRequest(BaseModel):
    topic: str
    user_stance: str = ""
    user_message: str
    history: List[Message] = []

class SparResponse(BaseModel):
    reply: str
    round: int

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
    headers = {
        "Authorization": f"Api-Key {API_KEY}",
        "Content-Type": "application/json",
    }
    
    if system_prompt:
        messages = [{"role": "system", "text": system_prompt}] + messages
    
    body = {
        "modelUri": f"gpt://{FOLDER_ID}/yandexgpt-5.1", 
        "completionOptions": {
            "stream": False,
            "temperature": 0.9 if system_prompt == THEMES_PROMPT else 0.6,
            "maxTokens": str(max_tokens),
        },
        "messages": messages,
    }
    
    async with httpx.AsyncClient(timeout=25) as client:
        resp = await client.post(url, headers=headers, json=body)
        if resp.status_code != 200:
            logger.error(f"YandexGPT Error: {resp.text}")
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
        leaderboard = []
        for idx, res in enumerate(top_results):
            leaderboard.append({
                "rank": idx + 1,
                "topic": res.topic,
                "score": res.user_score,
                "date": res.created_at.strftime("%d.%m.%Y") if res.created_at else ""
            })
        return {"leaderboard": leaderboard}
    except Exception as e:
        logger.error(f"Ошибка получения таблицы лидеров: {e}")
        return {"leaderboard": []}


@app.get("/api/themes")
async def get_themes():
    """Генерирует 6 тем (по одной на категорию)"""
    themes = []
    categories = ["Технологии", "Философия", "Отношения", "Будущее", "Смешные", "18+"]
    
    try:
        # Пытаемся сгенерировать темы через ИИ
        task = asyncio.create_task(call_llm(
            [{"role": "user", "text": "Придумай 6 тем по одной для каждой категории."}], 
            system_prompt=THEMES_PROMPT, 
            max_tokens=400
        ))
        response = await asyncio.wait_for(task, timeout=12.0)
        
        # Разбираем ответ вида "Категория: Тема"
        for line in response.strip().split('\n'):
            line = line.strip()
            if ":" in line:
                parts = line.split(":", 1)
                theme_text = parts[1].strip()
                theme_text = re.sub(r'^[\d\.\-\*\s"«»]+', '', theme_text).strip()
                theme_text = re.sub(r'["»]+$', '', theme_text).strip()
                
                if theme_text and 10 < len(theme_text) < 150 and is_topic_safe(theme_text):
                    themes.append(theme_text)
                        
    except Exception as e:
        logger.error(f"ИИ не справился: {e}")
    
    # Если ИИ не выдал нужное количество, добиваем из списка категорий
    if len(themes) < 6:
        logger.info(f"ИИ сгенерировал {len(themes)} тем. Добиваем...")
        random.shuffle(categories)
        for cat in categories:
            if len(themes) >= 6:
                break
            cat_list = CATEGORY_THEMES.get(cat, [])
            random.shuffle(cat_list)
            for t in cat_list:
                if t not in themes and is_topic_safe(t):
                    themes.append(t)
                    break
    
    # Перемешиваем финальный список
    random.shuffle(themes)
    
    # Отдаем 6 тем
    return {"themes": themes[:6]}


@app.post("/api/spar", response_model=SparResponse)
async def spar(req: SparRequest):
    try:
        if req.user_stance:
            stance_instruction = f"Пользователь занял позицию: '{req.user_stance}'. Твоя задача — занять ПРОТИВОПОЛОЖНУЮ позицию."
        else:
            stance_instruction = "Ты сам должен определить противоположную позицию по теме."

        prompt = SYSTEM_PROMPT.format(topic=req.topic)
        prompt += f"\n{stance_instruction}"

        messages = [{"role": m.role, "text": m.text} for m in req.history]
        messages.append({"role": "user", "text": req.user_message})

        reply = await call_llm(messages, system_prompt=prompt)
        reply = sanitize_reply(reply)

        return SparResponse(reply=reply, round=len(req.history) // 2 + 1)
    except Exception as e:
        logger.error(f"ОШИБКА В SPAR: {repr(e)}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/verdict", response_model=VerdictResponse)
async def verdict(req: VerdictRequest, db: Session = Depends(get_db)):
    transcript = "\n".join(
        f"{'ПОЛЬЗОВАТЕЛЬ' if m.role == 'user' else 'ИИ'}: {m.text}"
        for m in req.history
    )

    judge_messages = [{
        "role": "user",
        "text": f"Вот стенограмма спора:\n\n{transcript}\n\nВынеси вердикт строго по формату."
    }]
    
    result = await call_llm(judge_messages, system_prompt=JUDGE_PROMPT.format(topic=req.topic))

    user_score_match = re.search(r"Оценка Пользователь:\s*(\d+)", result)
    ai_score_match = re.search(r"Оценка ИИ:\s*(\d+)", result)

    user_score = int(user_score_match.group(1)) if user_score_match else 5
    ai_score = int(ai_score_match.group(1)) if ai_score_match else 5

    total_score = user_score + ai_score
    if total_score == 0:
        final_score = 5000
    else:
        final_score = round((user_score / total_score) * 10000)

    result = re.sub(r"Баллы:\s*\d+", "", result).strip()
    result += f"\n\nБаллы: {final_score}"

    try:
        new_debate = DebateResult(
            topic=req.topic,
            user_score=final_score,
            ai_score=10000 - final_score
        )
        db.add(new_debate)
        db.commit()
        db.refresh(new_debate)
        logger.info(f"✅ Результат сохранен: {final_score}")
    except Exception as e:
        logger.error(f"❌ Ошибка сохранения: {repr(e)}")
        db.rollback()

    return VerdictResponse(verdict=result)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
