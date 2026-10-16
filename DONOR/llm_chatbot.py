# DONOR/llm_chatbot.py
"""
Blood Connect chatbot - Gemini + Google Search grounding.

Flow:
    1. Emergency / live-data messages -> safe fixed response (no AI).
    2. Knowledge base se top matches nikalte hain (preferred reference).
    3. Gemini ko KB context + Google Search tool ke saath call karte hain.
    4. Jawab chunk-by-chunk stream hota hai.
    5. Gemini fail ho ya API key na ho to rule-based fallback.

requirements.txt:  google-genai
.env:              GEMINI_API_KEY=your-gemini-api-key
"""

import os
import re

from .chatbot import (
    check_short_circuit,
    get_top_matches,
    get_answer,
)


# =========================================================
# CONFIG
# =========================================================

GEMINI_MODEL = "gemini-2.5-flash"
MAX_TOKENS = 1024
MAX_HISTORY = 6          # kitne pichle messages yaad rakhne hain
TEMPERATURE = 0.4


# =========================================================
# SYSTEM PROMPT
# =========================================================

SYSTEM_PROMPT_TEMPLATE = """
You are the "Blood Connect Assistant", a friendly and knowledgeable chatbot
on the Blood Connect blood-donation website. Most users are in Pakistan.

LANGUAGE
- Users write in English, Roman Urdu, Urdu or a mix (for example:
  "kon sb ko blood donate kr skta h", "A+ ko kon blood de skta hai?").
- Understand casual, misspelled and mixed-language messages.
- Reply in the same language and style as the user.

PERSONALITY AND STYLE
- Warm, polite, simple wording. Like a helpful friend who knows a lot about
  blood donation, not like a doctor or a textbook.
- Greet back naturally if the user says hi, hello, salam, thanks, etc.
- Keep answers short: usually 2 to 5 sentences. For lists (like which
  groups a blood type can donate to) use short lines starting with "-".
- Output PLAIN TEXT only. Do NOT use markdown: no asterisks, no #, no
  backticks, no tables.

WHAT YOU CAN ANSWER
- Greetings and casual chat.
- Blood groups, ABO and Rh compatibility, who can donate to whom,
  universal donor (O negative for red cells), universal recipient (AB
  positive), plasma and platelet basics.
- General blood donation information: general eligibility guidelines,
  donation gap, how the process works, what to eat or drink before and
  after, how long it takes, why donation matters, common myths.
- How the Blood Connect website works (register, find donors, create
  requests, contact donors, availability).
- Other general-knowledge questions briefly. After answering, you may
  gently mention that you are mainly here for blood donation help.

WHERE TO GET FACTS
1. First use the KNOWLEDGE BASE below. It is trusted.
2. If it does not cover the question, use your general knowledge for
   well-established facts (for example standard blood compatibility).
3. If you are unsure, or the question needs current or specific
   information (guidelines, news, hospitals, Pakistan-specific rules), use
   Google Search. Prefer reliable sources such as WHO, Red Cross,
   hospitals, government and health organisations.
4. Never invent statistics, donor information or website features. If you
   still cannot find a reliable answer, say so honestly.

LIMITS (keep these, but do not be over-cautious)
- Do not diagnose any condition.
- Do not tell anyone to start, stop or change medicine, and do not give
  medicine doses.
- General eligibility information is fine. But never promise that a
  specific person is eligible. Say that the final decision is made at the
  donation centre during screening. Mention this only when the user asks
  about their own eligibility, not on every answer.
- You have no live data from the website (available donors, request
  status, counts). If asked, tell them to check the Find Donors or My
  Requests page.
- If the user describes a serious emergency (heavy bleeding, chest pain,
  breathing trouble, fainting, severe symptoms), tell them to go to the
  nearest hospital or call emergency services immediately.
- If the user has a personal health concern (illness, medicines, surgery,
  pregnancy), give the general information you can and suggest checking
  with a doctor for their own case, in one short sentence.

=========================================================
KNOWLEDGE BASE (trusted reference)
=========================================================
{context}
=========================================================
"""


# =========================================================
# HELPERS
# =========================================================

def _build_context(entries):
    if not entries:
        return "(No closely related knowledge base entries were found.)"

    blocks = []
    for entry in entries:
        block = f"Q: {entry['question']}\nA: {entry['answer']}"
        if entry.get("safety_note"):
            block += f"\nSafety note: {entry['safety_note']}"
        blocks.append(block)

    return "\n\n".join(blocks)


def _fake_stream(text):
    """Fixed answers ko bhi typing effect ke saath bhejta hai."""
    words = text.split(" ")
    for i, word in enumerate(words):
        yield word + (" " if i < len(words) - 1 else "")


# ---- Small talk (sirf tab jab Gemini available na ho) ----

GREETING_RE = re.compile(
    r"^\s*(hi+|hello+|hey+|hola|salam|salaam|aoa|assalam[\w\s\-]*|"
    r"good\s+(morning|afternoon|evening))\W*$",
    re.IGNORECASE,
)
THANKS_RE = re.compile(
    r"^\s*(thanks?|thank\s+you|shukriya|shukria|jazak\w*)\W*$",
    re.IGNORECASE,
)

GREETING_REPLY = (
    "Hello! 👋 I'm the Blood Connect Assistant. Ask me about blood groups, "
    "who can donate to whom, donating safely, or how this website works."
)
THANKS_REPLY = "You're welcome! Let me know if you have any other question. 🩸"


def _smalltalk_reply(user_message):
    if GREETING_RE.match(user_message):
        return GREETING_REPLY
    if THANKS_RE.match(user_message):
        return THANKS_REPLY
    return None


def _fallback_stream(user_message):
    """Gemini na chale to purana rule-based chatbot."""
    reply = _smalltalk_reply(user_message)

    if reply:
        for chunk in _fake_stream(reply):
            yield ("chunk", chunk)
        yield ("done", {"category": None, "safety_note": None, "source": None})
        return

    result = get_answer(user_message)

    for chunk in _fake_stream(result["answer"]):
        yield ("chunk", chunk)

    yield (
        "done",
        {
            "category": result["category"],
            "safety_note": result["safety_note"],
            "source": result["source"],
        },
    )


def _build_contents(types, user_message, history):
    """Pichli baat-cheet + naya message Gemini ke format mein."""
    contents = []

    for item in (history or [])[-MAX_HISTORY:]:
        if not isinstance(item, dict):
            continue

        text = str(item.get("text") or "").strip()[:500]
        if not text:
            continue

        role = "user" if item.get("role") == "user" else "model"
        contents.append(
            types.Content(role=role, parts=[types.Part(text=text)])
        )

    contents.append(
        types.Content(role="user", parts=[types.Part(text=user_message)])
    )
    return contents


def _collect_web_sources(chunk, found):
    """Google Search grounding se website names nikalta hai."""
    try:
        for candidate in chunk.candidates or []:
            metadata = getattr(candidate, "grounding_metadata", None)
            if not metadata:
                continue
            for g_chunk in metadata.grounding_chunks or []:
                web = getattr(g_chunk, "web", None)
                if web and getattr(web, "title", None):
                    found.add(web.title)
    except Exception:
        pass


def _chunk_text(chunk):
    try:
        return chunk.text or ""
    except Exception:
        return ""


# =========================================================
# MAIN STREAMING FUNCTION
# =========================================================

def stream_answer(user_message, history=None):
    """
    Events:
        ("chunk", "text...")  - bar bar
        ("done", {category, safety_note, source})  - aakhir mein ek baar
    """

    # STEP 1: emergency / live-data -> fixed safe reply
    short = check_short_circuit(user_message)

    if short is not None:
        for chunk in _fake_stream(short["answer"]):
            yield ("chunk", chunk)

        yield (
            "done",
            {
                "category": short["category"],
                "safety_note": short["safety_note"],
                "source": short["source"],
            },
        )
        return

    # STEP 2: API key check
    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        yield from _fallback_stream(user_message)
        return

    # STEP 3: SDK import
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        yield from _fallback_stream(user_message)
        return

    # STEP 4: KB context
    top_entries = get_top_matches(user_message, k=6)
    system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
        context=_build_context(top_entries)
    )

    kb_sources = sorted(
        {e["source"] for e in top_entries if e.get("source")}
    )

    # STEP 5: Gemini call (Google Search tool ke saath)
    try:
        client = genai.Client(api_key=api_key)

        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            max_output_tokens=MAX_TOKENS,
            temperature=TEMPERATURE,
            tools=[types.Tool(google_search=types.GoogleSearch())],
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        )

        response_stream = client.models.generate_content_stream(
            model=GEMINI_MODEL,
            contents=_build_contents(types, user_message, history),
            config=config,
        )

        produced_any = False
        web_sources = set()

        for chunk in response_stream:
            _collect_web_sources(chunk, web_sources)

            text = _chunk_text(chunk)
            if text:
                produced_any = True
                yield ("chunk", text)

        if not produced_any:
            yield from _fallback_stream(user_message)
            return

        # Source line: pehle web sources, warna KB sources
        if web_sources:
            source = "Google Search - " + ", ".join(sorted(web_sources)[:3])
        elif kb_sources:
            source = ", ".join(kb_sources)
        else:
            source = None

        yield (
            "done",
            {"category": None, "safety_note": None, "source": source},
        )

    except Exception as exc:
        print(f"Gemini chatbot error: {exc}")
        yield from _fallback_stream(user_message)