import json
from django.http import JsonResponse, StreamingHttpResponse
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_protect
from ..chatbot import get_answer
from ..security import rate_limit
from ..llm_chatbot import stream_answer








# =========================================================
# CHATBOT ASK ENDPOINT (non-streaming, kept for compatibility)
# =========================================================

# Handles chatbot requests without streaming.
# It receives a user's message in JSON, gets the chatbot answer,
# and returns the complete response as JSON.
@require_POST
@csrf_protect
@rate_limit("chatbot", limit=20, window=60, json=True)
def chatbot_ask(request):
    """
    Non-streaming fallback endpoint. Floating widget ab chatbot_ask_stream
    use karta hai, lekin ye endpoint kisi aur client (e.g. mobile app,
    simple integration) ke liye rakha gaya hai jo streaming support na
    kare.

    Request body (JSON): {"message": "How often can I donate blood?"}
    Response (JSON): {"answer": "...", "category": "...", "safety_note": "..."}
    """
    try:
        body = json.loads(request.body.decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid request body."}, status=400)

    message = (body.get("message") or "").strip()

    if not message:
        return JsonResponse({"error": "Message is required."}, status=400)

    # Message ki length limit rakhte hain taake abuse na ho.
    message = message[:500]

    result = get_answer(message)

    return JsonResponse(
        {
            "answer": result["answer"],
            "category": result["category"],
            "safety_note": result["safety_note"],
            "source": result["source"],
        }
    )











# =========================================================
# CHATBOT ASK ENDPOINT (streaming, used by the chat widget)
# =========================================================

# Handles chatbot requests using streaming.
# It sends the AI response in small chunks so the user can
# see the answer being generated gradually in the chat widget.
@require_POST
@csrf_protect
@rate_limit("chatbot", limit=20, window=60, json=True)
def chatbot_ask_stream(request):
    try:
        body = json.loads(request.body.decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid request body."}, status=400)

    message = (body.get("message") or "").strip()

    if not message:
        return JsonResponse({"error": "Message is required."}, status=400)

    message = message[:500]

    # Pichli baat-cheet (optional, max 6 messages)
    raw_history = body.get("history")
    history = []
    if isinstance(raw_history, list):
        for item in raw_history[-6:]:
            if isinstance(item, dict):
                history.append(
                    {
                        "role": "user" if item.get("role") == "user" else "bot",
                        "text": str(item.get("text") or "")[:500],
                    }
                )

    def event_stream():
        try:
            for event_type, payload in stream_answer(message, history):
                if event_type == "chunk":
                    for line in payload.replace("\r", "").split("\n"):
                        yield f"data: {line}\n"
                    yield "\n"

                elif event_type == "done":
                    yield "event: done\n"
                    yield f"data: {json.dumps(payload)}\n\n"

        except Exception:  # pragma: no cover
            # Never send internal exception text to the browser.
            yield "event: error\n"
            yield f"data: {json.dumps({'error': 'Something went wrong. Please try again.'})}\n\n"

    response = StreamingHttpResponse(
        event_stream(), content_type="text/event-stream"
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response