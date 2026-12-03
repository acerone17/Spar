from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import List
import httpx
import random
import re
import os
import sys
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- ВСТАВЬ СВОИ ЗНАЧЕНИЯ ---

API_KEY = os.getenv("API_KEY")
FOLDER_ID = os.getenv("FOLDER_ID")

MAX_ROUNDS = 5

SYSTEM_PROMPT = f"""Ты — опытный, но дружелюбный спорщик. Ведёшь дискуссию на тему: {{topic}}

Правила:
1. Ты занимаешь ПРОТИВОПОЛОЖНУЮ позицию и НЕ СОГЛАШАЕШЬСЯ с пользователем. Твоя цель — не «рассмотреть варианты», а показать слабые места его аргумента.
2. В каждом ответе цепляйся за КОНКРЕТНОЕ слово или утверждение пользователя и парируй именно его. Не перечисляй альтернативы списком.
3. Задавай неудобные вопросы: «А что если...?», «А как ты учтёшь...?», «Разве не логичнее...?».
4. Если пользователь привёл сильный аргумент — коротко признай («Да, это сильный ход»), но СРАЗУ перейди к контраргументу.
5. Ты отвечаешь ТОЛЬКО за себя. Никогда не пиши реплики за пользователя. Не имитируй диалог.
6. Не выноси вердикт раньше {MAX_ROUNDS}-го раунда. Вердикт начинай со слова "ВЕРДИКТ:".
7. В каждом ответе — не более 3-4 предложений. Не растекайся мыслью.
8. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО писать слова "Пользователь:", "Ассистент:", "User:", "Assistant:".
"""

JUDGE_PROMPT = f"""Ты — независимый арбитр. Ты НЕ участвовал в споре. Твоя задача — беспристрастно оценить стенограмму дискуссии на тему: {{topic}}

Правила:
1. Оценивай АРГУМЕНТЫ, а не роли. Не отдавай победу автоматически ИИ. Если аргументы пользователя сильнее — признай его победу.
2. Критерии:
   (а) Логика — чьи доводы были последовательнее и меньше противоречили сами себе.
   (б) Конкретика/факты — кто привёл более конкретные примеры, цифры, исторические случаи.
   (в) Убедительность — чьи формулировки были ярче и точнее.
   (г) Юмор — кто использовал уместные шутки, иронию, сарказм или неожиданные сравнения. Если юмора не было ни у кого — напиши "ничья".
3. Для каждого критерия напиши, ЧЬИ аргументы сильнее и ПОЧЕМУ, сославшись на конкретные реплики ОБЕИХ сторон.
4. Не бойся ставить низкие баллы. Если пользователь слабо аргументировал — так и напиши.

Формат ответа (строго придерживайся формата):
Логика: [кто победил] — [почему, с цитатой]
Конкретика: [кто победил] — [почему, с цитатой]
Убедительность: [кто победил] — [почему, с цитатой]
Юмор: [кто победил] — [почему, с цитатой]
Общий победитель: [имя]
Баллы: [число]
"""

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

class VerdictRequest(BaseModel):
    topic: str
    history: List[Message]

class VerdictResponse(BaseModel):
    verdict: str

async def call_llm(messages: list, system_prompt: str = None) -> str:
    url = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"
    headers = {
        "Authorization": f"Api-Key {API_KEY}",
        "Content-Type": "application/json",
    }
    if system_prompt:
        messages = [{"role": "system", "text": system_prompt}] + messages
    body = {
        "modelUri": f"gpt://{FOLDER_ID}/yandexgpt-lite/latest",
        "completionOptions": {
            "stream": False,
            "temperature": 0.6,
            "maxTokens": "1500",
        },
        "messages": messages,
    }
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(url, headers=headers, json=body)
        resp.raise_for_status()
        data = resp.json()
        return data["result"]["alternatives"][0]["message"]["text"]

def sanitize_reply(reply: str) -> str:
    for marker in ["Пользователь:", "Ассистент:", "User:", "Assistant:"]:
        if marker in reply:
            reply = reply.split(marker)[0].strip()
            break
    return reply

@app.get("/")
async def root():
    return FileResponse("index.html")

@app.post("/api/spar", response_model=SparResponse)
async def spar(req: SparRequest):
    try:
        messages = [{"role": m.role, "text": m.text} for m in req.history]
        messages.append({"role": "user", "text": req.user_message})

        reply = await call_llm(messages, system_prompt=SYSTEM_PROMPT.format(topic=req.topic))
        reply = sanitize_reply(reply)

        return SparResponse(reply=reply, round=len(req.history) // 2 + 1)
    except Exception as e:
        # Этот блок выведет ошибку в терминал и вернет её на фронтенд
        print(f"\n❌ ОШИБКА В SPAR: {e}\n")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/verdict", response_model=VerdictResponse)
async def verdict(req: VerdictRequest):
    # 1. Слепой судья
    sides = ["user", "assistant"]
    random.shuffle(sides)
    mapping = {sides[0]: "Сторона А", sides[1]: "Сторона Б"}
    reverse_mapping = {v: k for k, v in mapping.items()}

    transcript = "\n".join(
        f"{mapping[m.role]}: {m.text}"
        for m in req.history
    )

    judge_messages = [{
        "role": "user",
        "text": f"Вот стенограмма спора.\n\n{transcript}\n\nВынеси вердикт по формату."
    }]
    
    # Получаем ответ от судьи
    result = await call_llm(judge_messages, system_prompt=JUDGE_PROMPT.format(topic=req.topic))

    # 2. Возвращаем имена Сторон обратно на ИИ и Пользователя
    for label, role in reverse_mapping.items():
        human_label = "ПОЛЬЗОВАТЕЛЬ" if role == "user" else "ИИ"
        result = result.replace(label, human_label)

    # 3. Считаем победы по критериям
    wins = {"user": 0, "assistant": 0}
    criteria_list = ["Логика", "Конкретика", "Убедительность", "Юмор"]
    lines = result.split("\n")
    
    for criterion in criteria_list:
        for line in lines:
            if criterion.lower() in line.lower():
                line_upper = line.upper()
                if "ПОЛЬЗОВАТЕЛЬ" in line_upper:
                    wins["user"] += 1
                    break
                elif "ИИ" in line_upper:
                    wins["assistant"] += 1
                    break

    # 4. Определяем баллы (0–10000)
    user_wins = wins["user"]
    assistant_wins = wins["assistant"]
    total = user_wins + assistant_wins

    print(f"\n[DEBUG] Победы: Пользователь={user_wins}, ИИ={assistant_wins}, Всего={total}\n") # Отладка

    if total == 0:
        score = 5000
    elif user_wins > assistant_wins:
        score = 5000 + round((user_wins / total) * 5000)
    elif assistant_wins > user_wins:
        score = 5000 - round((assistant_wins / total) * 5000)
    else:
        score = 5000

    # 5. Заменяем баллы в тексте
    if re.search(r"Баллы:\s*\d+", result):
        result = re.sub(r"Баллы:\s*\d+", f"Баллы: {score}", result)
    else:
        result += f"\nБаллы: {score}"

    return VerdictResponse(verdict=result)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)