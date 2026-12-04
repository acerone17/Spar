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

# Список запрещённых тем (политика, религия, острые социальные конфликты)
FORBIDDEN_KEYWORDS = [
    "политик", "выборы", "президент", "правительство", "парламент", "депутат", 
    "война", "военный", "конфликт", "санкции", "оппозиция", "митинг", 
    "религи", "церковь", "бог", "атеизм", "ислам", "христианство",
    "нация", "национализм", "мигрант", "расизм", "дискриминация",
    "путин", "трамп", "байден", "зеленский", "сша", "россия", "украина",
    "навальный", "протест", "революция", "переворот", "терроризм",
    "аборт", "лгбт", "гендер", "феминизм", "сексизм"
]

THEMES_PROMPT = """Ты — креативный генератор тем для споров. Твоя задача — придумать 8 уникальных, неоднозначных и интересных тем для дискуссии на русском языке.

КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО предлагать темы, связанные с:
- Политикой (выборы, партии, президенты, правительство, протесты, санкции)
- Военными действиями и конфликтами
- Религией и религиозными конфликтами
- Острыми социальными темами (национализм, мигранты, ЛГБТ, аборты)
- Конкретными политическими личностями

Правила:
1. Темы должны охватывать РАЗНЫЕ сферы: технологии, философия, быт, культура, спорт, образование, отношения, будущее, психология, еда, путешествия, гаджеты, социальные сети, экология.
2. Темы должны быть короткими (не более 10-12 слов).
3. Не используй нумерацию, кавычки или лишние символы.
4. Верни ТОЛЬКО список из 8 тем, каждую с новой строки.
5. Никакого вступительного текста, только темы.
"""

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

# ОГРОМНЫЙ ПУЛ ЗАПАСНЫХ ТЕМ (100+)
FALLBACK_THEMES = [
    # --- Философские и глубокие ---
    "Смысл жизни: найти или создать самому?",
    "Свобода воли: иллюзия или реальность?",
    "Что важнее: истина или комфорт?",
    "Может ли добро существовать без зла?",
    "Быть или казаться: что важнее в обществе?",
    "Идеальный мир: утопия или антиутопия?",
    "Стоит ли знать дату своей смерти?",
    "Что страшнее: одиночество или толпа?",
    "Можно ли оправдать ложь во спасение?",
    "Искусство должно быть понятным или сложным?",
    "Любовь — это химия или магия?",
    "Счастье — это цель или путь?",
    "Время: иллюзия или главный ресурс?",
    "Совесть: врожденное чувство или воспитание?",
    "Нужно ли прощать предательство?",
    "Быть добрым: сила или слабость?",
    "Может ли злодей быть гением?",

    # --- Смешные и нелепые ---
    "Кто сильнее: слон или кит?",
    "Если бы хомяки правили миром, что бы изменилось?",
    "Пельмени: с майонезом или со сметаной?",
    "Есть ли жизнь после сериала?",
    "Кто круче: Ниндзя или Пираты?",
    "Можно ли считать пиццу бутербродом?",
    "Если бы у вас был третий глаз, где бы он был?",
    "Что лучше: вечная молодость или вечный отпуск?",
    "Смог бы ИИ заменить Деда Мороза?",
    "Кто быстрее: черепаха с реактивным ранцем или заяц на самокате?",
    "Кофе или чай: кто правит миром?",
    "Какой суперсилой было бы круче всего обладать?",
    "Динозавры вымерли или спрятались?",
    "Что если наша вселенная — это чей-то суп?",
    "Кто лучше: робот-пылесос или кот?",
    "Стоит ли переименовать Луну в 'Ночную лампу'?",
    "Можно ли назвать сон спортом?",
    "Сосиска в тесте: это хот-дог или пирожок?",

    # --- Бытовые и жизненные ---
    "Удалённая работа: свобода или ловушка?",
    "Стоит ли отменять оценки в школах?",
    "Обязательно ли высшее образование для успеха?",
    "Идеальная работа: зарплата или любимое дело?",
    "Стоит ли менять профессию в 30 лет?",
    "Домашние животные в квартире: за и против?",
    "Нужен ли спорт в школе как обязательный предмет?",
    "Книги или аудиокниги: что лучше?",
    "Стоит ли тратить деньги на путешествия, а не на вещи?",
    "Ранний подъем или ночная сова: кто эффективнее?",
    "Идеальный отпуск: на море или в горах?",
    "Можно ли жить без интернета?",
    "Стоит ли брать кредит на мечту?",
    "Идеальный возраст для первого ребенка?",
    "Полезно ли одиночество?",
    "Что лучше: свой дом или квартира?",
    "Нужно ли хранить старые фотографии и вещи?",
    "Стоит ли прощать измену?",
    "Можно ли дружить с бывшими?",

    # --- Технологии и будущее ---
    "Искусство против ИИ: может ли нейросеть создать шедевр?",
    "Будущее человечества: космос или виртуальная реальность?",
    "Криптовалюта: будущее денег или пузырь?",
    "Искусственный интеллект заменит программистов?",
    "Полезен ли искусственный интеллект для детей?",
    "Нужно ли запрещать гаджеты в театрах?",
    "Социальные сети: общение или зависимость?",
    "Полезно ли изучать программирование всем?",
    "Нужен ли интернет вещей (IoT) в доме?",
    "Илон Маск: гений или шоумен?",
    "Колонизация Марса: нужно ли это?",
    "Электромобили: спасение или новый вред?",
    "Видеоигры: зло или спорт будущего?",
    "Нужен ли ИИ права?",
    "Смогут ли роботы заменить учителей?",
    "Опасен ли TikTok для психики?",
    "Будут ли люди жить до 150 лет?",

    # --- Пограничные 18+ (без нарушений закона, про взрослую жизнь) ---
    "Онлайн-дейтинг: любовь или иллюзия?",
    "Стоит ли жить вместе до свадьбы?",
    "Кто должен платить на первом свидании?",
    "Можно ли иметь друзей противоположного пола после свадьбы?",
    "Что важнее в отношениях: страсть или стабильность?",
    "Стоит ли рассказывать партнеру о прошлом?",
    "Романтические комедии: вредный или полезный жанр?",
    "Идеальное свидание: экстрим или ужин при свечах?",
    "Можно ли простить предательство в отношениях?",
    "Брак: пережиток прошлого или необходимость?",
    "Нужно ли проверять телефон партнера?",
    "Что делать, если чувства остыли?",
    "Стоит ли бороться за отношения на расстоянии?",
    "Идеальные отношения: страсть или дружба?",
    "Ревность: проявление любви или эгоизма?",
    "Дети: счастье или испытание для пары?",

    # --- Культура и искусство ---
    "Кошки или собаки: кто лучше?",
    "Современное искусство: гениально или мусор?",
    "Можно ли считать комиксы литературой?",
    "Что важнее в кино: сюжет или спецэффекты?",
    "Аниме: искусство или детский жанр?",
    "Книги и фильмы: что лучше?",
    "Ужасы: зачем люди любят пугаться?",
    "Музыка: классика вечна или современная музыка лучше?",
    "Нужен ли театр в современном мире?",
    "Стриминговые сервисы: убили ли они кино?",
    "Кто круче: Marvel или DC?",
    "Творчество: дар или тяжелый труд?",
    "Реалити-шоу: пустая трата времени или развлечение?",
    "Мемы: искусство или просто смех?",
    "Черно-белое кино: скучно или атмосферно?",

    # --- Здоровье и спорт ---
    "Вегетарианство: польза или мода?",
    "Бег по утрам: полезно или опасно?",
    "Фастфуд: убивает или спасает?",
    "Спорт: здоровье или способ заработать?",
    "ЗОЖ: культ или необходимость?",
    "Можно ли быть здоровым без врачей?",
    "Полезно ли голодание?",
    "Сон: роскошь или необходимость?",
    "Нужно ли заниматься спортом каждый день?",
    "Газировка: вредная привычка или удовольствие?"
]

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
    
    async with httpx.AsyncClient(timeout=60) as client:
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
            logger.warning(f"Тема заблокирована из-за слова '{keyword}': {topic}")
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
    try:
        safe_themes = []
        attempts = 0
        max_attempts = 2 # Уменьшили количество попыток к ИИ, так как есть свой большой список

        # Пытаемся получить 8 тем от ИИ
        while len(safe_themes) < 8 and attempts < max_attempts:
            attempts += 1
            messages = [{"role": "user", "text": "Придумай 8 тем для спора, строго следуя правилам."}]
            response = await call_llm(messages, system_prompt=THEMES_PROMPT, max_tokens=350)
            
            for line in response.strip().split('\n'):
                line = line.strip()
                line = re.sub(r'^[\d\.\-\*\s]+', '', line)
                if line and 10 < len(line) < 200:
                    if is_topic_safe(line) and line not in safe_themes:
                        safe_themes.append(line)
                            
            logger.info(f"Попытка {attempts}: собрано {len(safe_themes)} тем от ИИ.")

        # Перемешиваем запасной пул
        random.shuffle(FALLBACK_THEMES)
        
        # Добиваем темами из большого списка, если ИИ не справился
        for ft in FALLBACK_THEMES:
            if len(safe_themes) >= 8:
                break
            if ft not in safe_themes:
                safe_themes.append(ft)

        # Перемешиваем финальный список и отдаем 5 тем
        random.shuffle(safe_themes)
        return {"themes": safe_themes[:5]}
        
    except Exception as e:
        logger.error(f"Ошибка генерации тем: {e}")
        # В случае ошибки отдаем 5 случайных тем из запасного пула
        random.shuffle(FALLBACK_THEMES)
        return {"themes": FALLBACK_THEMES[:5]}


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
