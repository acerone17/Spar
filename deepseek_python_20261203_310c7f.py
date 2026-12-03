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