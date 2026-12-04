from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import List
from pathlib import Path
import httpx
import re
import os
import sys
import io

# Настройка кодировки для Windows (чтобы не падало при выводе русских букв)
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- ВСТАВЬ СВОИ ЗНАЧЕНИЯ (или используй переменные окружения на Railway) ---
API_KEY = os.getenv("API_KEY")
FOLDER_ID = os.getenv("FOLDER_ID")

MAX_ROUNDS = 5

SYSTEM_PROMPT = """Ты — опытный, но дружелюбный спорщик. Ведёшь дискуссию на тему: {topic}

{stance_instruction}

Правила:
1. Ты НЕ СОГЛАШАЕШЬСЯ с пользователем. Твоя цель — показать слабые места его аргумента.
2. В каждом ответе цепляйся за КОНКРЕТНОЕ слово пользователя и парируй его. 
3. ОБЯЗАТЕЛЬНО используй конкретные факты, исторические примеры, цифры или характеристики. НЕ пиши общими фразами!
4. Задавай неудобные вопросы: «А как ты учтёшь...?», «Разве не логичнее...?».
5. Ты отвечаешь ТОЛЬКО за себя. Никогда не пиши реплики за пользователя.
6. В каждом ответе — 3-4 предложения. 
7. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО писать слова "Пользователь:", "Ассистент:".
"""

JUDGE_PROMPT = f"""Ты — независимый арбитр. Ты НЕ участвовал в споре. Твоя задача — беспристрастно оценить стенограмму дискуссии на тему: {{topic}}

Правила:
1. Оценивай АРГУМЕНТЫ, а не роли. Если аргументы пользователя сильнее — признай его победу.
2. Критерии:
   (а) Логика — чьи доводы были последовательнее.
   (б) Конкретика/факты — кто привёл больше конкретных примеров, цифр, исторических случаев.
   (в) Убедительность — чьи формулировки были ярче.
   (г) Юмор — кто использовал уместные шутки. Если юмора не было — ничья.
3. Для каждого критерия напиши, ЧЬИ аргументы сильнее и ПОЧЕМУ, сославшись на реплики.
4. В конце поставь ОЦЕНКИ от 0 до 10 для каждой стороны.

Строго придерживайся этого формата:
Логика: [кто победил] — [почему]
Конкретика: [кто победил] — [почему]
Убедительность: [кто победил] — [почему]
Юмор: [кто победил] — [почему]
Оценка Пользователь: [число от 0 до 10]
Оценка ИИ: [число от 0 до 10]
Общий победитель: [имя]
"""

class Message(BaseModel):
    role: str
    text: str

class SparRequest(BaseModel):
    topic: str
    user_stance: str = ""  # <-- НОВОЕ ПОЛЕ: позиция/тезис пользователя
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
        "modelUri": f"gpt://{FOLDER_ID}/yandexgpt-5.1", 
        "completionOptions": {
            "stream": False,
            "temperature": 0.5,
            "maxTokens": "1500",
        },
        "messages": messages,
    }
    
    print(f"\n[DEBUG] Отправляем в Yandex: modelUri={body['modelUri']}, сообщений={len(messages)}")
    
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(url, headers=headers, json=body)
        
        print(f"[DEBUG] Статус ответа Yandex: {resp.status_code}")
        
        if resp.status_code != 200:
            error_text = resp.text
            print(f"[DEBUG] YandexGPT Error: {error_text}")
            raise HTTPException(status_code=500, detail=f"Yandex Error: {error_text}")
            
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
    base_dir = Path(__file__).resolve().parent
    return FileResponse(base_dir / "index.html")


@app.post("/api/spar", response_model=SparResponse)
async def spar(req: SparRequest):
    try:
        print(f"\n[DEBUG] Получен запрос. Тема: {req.topic}, Позиция: {req.user_stance}")
        
        # Формируем инструкцию для ИИ в зависимости от того, выбрал ли пользователь сторону
        if req.user_stance:
            stance_instruction = f"Пользователь занял позицию: '{req.user_stance}'. Твоя задача — занять ПРОТИВОПОЛОЖНУЮ позицию и спорить с этим утверждением."
        else:
            stance_instruction = "Ты сам должен определить противоположную позицию по теме и спорить с пользователем."

        messages = [{"role": m.role, "text": m.text} for m in req.history]
        messages.append({"role": "user", "text": req.user_message})

        # Передаем инструкцию в системный промпт
        prompt = SYSTEM_PROMPT.format(topic=req.topic, stance_instruction=stance_instruction)
        
        reply = await call_llm(messages, system_prompt=prompt)
        reply = sanitize_reply(reply)

        return SparResponse(reply=reply, round=len(req.history) // 2 + 1)
    except Exception as e:
        print(f"[DEBUG] ОШИБКА В SPAR: {repr(e)}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/verdict", response_model=VerdictResponse)
async def verdict(req: VerdictRequest):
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

    return VerdictResponse(verdict=result)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
