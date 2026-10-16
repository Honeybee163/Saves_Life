# DONOR/chatbot.py
"""
Blood Connect Chatbot engine.

Ye module chatbot ke liye "brain" ka kaam karta hai. Ye kisi external AI
service ko call nahi karta - is ki jagah ye humari apni curated knowledge
base (DONOR/data/blood_connect_kb.json) se best-matching answer dhoondta hai.

Design goals:
- No hardcoded LIVE application data (donor availability, request status
  counts, etc). Wo hamesha database se view layer mein fetch hoti hai.
- Simple, dependency-free matching (difflib + keyword overlap) so it runs
  fine on a serverless (Vercel) deployment without extra ML libraries.
- Clear, safe fallback messages jab koi confident match na mile, ya jab
  question aisi category mein aaye jo chatbot ko directly answer nahi karni
  chahiye (diagnosis, medication instructions, live data, emergencies).
"""
import json
import re
import difflib
from pathlib import Path
from functools import lru_cache

KB_PATH = Path(__file__).resolve().parent / "data" / "blood_connect_kb.json"

# Confidence threshold neeche se, agar best match is se kam score kare to
# hum "not confident" fallback dete hain instead of a wrong answer.
MATCH_THRESHOLD = 0.34

STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "am", "be", "do", "does",
    "did", "if", "i", "me", "my", "you", "your", "it", "to", "of", "in",
    "on", "for", "and", "or", "can", "should", "will", "how", "what",
    "when", "who", "which", "please", "kya", "hai", "ka", "ke", "ki",
    "mein", "se", "ko",
}





# Keywords jo batate hain ke user LIVE data maang raha hai (database se
# fetch honi chahiye, chatbot knowledge base se nahi).
LIVE_DATA_HINTS = [
    "available near me", "donor available", "near me right now",
    "how many pending", "has donor", "responded yet", "my requests today",
    "currently available", "live data", "live donor", "available donors now",
]


# Keywords jo emergency signal karte hain.
EMERGENCY_HINTS = [
    "emergency", "heavy bleeding", "bleeding heavily", "fainted",
    "unconscious", "chest pain", "can't breathe", "cannot breathe",
    "severe pain", "help urgent",
]

EMERGENCY_RESPONSE = (
    "This sounds like it could be a medical emergency. Please don't wait "
    "for a chatbot reply — contact your local emergency services or go to "
    "the nearest hospital right away."
)

LIVE_DATA_RESPONSE = (
    "I don't have access to live, real-time data (like current donor "
    "availability or your request status) — that information lives in the "
    "Blood Connect database and changes constantly. Please check the "
    "'Find Donors' or 'My Requests' page to see the latest live data."
)

FALLBACK_RESPONSE = (
    "I'm not fully sure I understood that. I can help with questions about "
    "blood groups, donor eligibility, donating blood safely, or using the "
    "Blood Connect website (registering, creating requests, contacting "
    "donors, etc). Could you rephrase your question, or ask about one of "
    "those topics?"
)


def _normalize(text):
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    tokens = [t for t in text.split() if t and t not in STOPWORDS]
    return tokens


@lru_cache(maxsize=1)
def _load_kb():
    with open(KB_PATH, encoding="utf-8") as f:
        data = json.load(f)
    entries = data["entries"]
    for e in entries:
        e["_tokens"] = set(_normalize(e["question"]))
    return entries


def _score(query_tokens, entry_tokens):
    if not query_tokens or not entry_tokens:
        return 0.0
    overlap = len(query_tokens & entry_tokens)
    jaccard = overlap / len(query_tokens | entry_tokens)
    return jaccard


def _contains_any(text_lower, hints):
    return any(h in text_lower for h in hints)


def check_short_circuit(user_message):
    """
    Emergency ya live-data type messages ko knowledge-base match se pehle
    hi pakar leta hai, taake in categories mein hamesha safe, consistent
    response mile - chahe rule-based matcher use ho ya LLM.

    Returns a result dict (same shape as get_answer) or None if no
    short-circuit applies.
    """
    if not user_message or not user_message.strip():
        return {
            "answer": "Please type a question and I'll try to help!",
            "matched_question": None,
            "category": None,
            "safety_note": None,
            "source": None,
            "confidence": 0.0,
        }

    text_lower = user_message.lower()

    if _contains_any(text_lower, EMERGENCY_HINTS):
        return {
            "answer": EMERGENCY_RESPONSE,
            "matched_question": None,
            "category": "Emergency and Safety",
            "safety_note": "Emergency detected — chatbot does not attempt to answer directly.",
            "source": None,
            "confidence": 1.0,
        }

    if _contains_any(text_lower, LIVE_DATA_HINTS):
        return {
            "answer": LIVE_DATA_RESPONSE,
            "matched_question": None,
            "category": "Live Application Data",
            "safety_note": "Live data must come from the Django database, not the static knowledge base.",
            "source": None,
            "confidence": 1.0,
        }

    return None


def _scored_entries(user_message):
    entries = _load_kb()
    query_tokens = set(_normalize(user_message))
    text_lower = user_message.lower()

    scored = []
    for entry in entries:
        score = _score(query_tokens, entry["_tokens"])
        # difflib ratio as a secondary signal, helps with short/rephrased
        # questions where keyword overlap alone is weak.
        ratio = difflib.SequenceMatcher(
            None, text_lower, entry["question"].lower()
        ).ratio()
        combined = (0.85 * score) + (0.15 * ratio)
        scored.append((combined, entry))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored


def get_top_matches(user_message, k=6):
    """
    Top-k knowledge-base entries return karta hai (highest score first).
    Ye LLM ko RAG context dene ke liye use hota hai, taake wo apni taraf
    se facts invent na kare balke humari curated KB se hi answer banaye.
    """
    scored = _scored_entries(user_message)
    return [entry for score, entry in scored[:k] if score > 0.05]


def get_answer(user_message):
    """
    User ka message le kar best matching knowledge-base answer return karta
    hai, ya phir ek safe fallback message.

    Ye pure rule-based (keyword/similarity) matching hai - koi external AI
    call nahi karta. Isay LLM-based llm_chatbot.stream_answer() ke fallback
    ke tor par bhi use kiya jata hai jab ANTHROPIC_API_KEY configured na ho.

    Returns a dict: {
        "answer": str,
        "matched_question": str | None,
        "category": str | None,
        "safety_note": str | None,
        "source": str | None,
        "confidence": float,
    }
    """
    short = check_short_circuit(user_message)
    if short is not None:
        return short

    scored = _scored_entries(user_message)
    best_score, best_entry = scored[0] if scored else (0.0, None)

    if best_entry is None or best_score < MATCH_THRESHOLD:
        return {
            "answer": FALLBACK_RESPONSE,
            "matched_question": None,
            "category": None,
            "safety_note": None,
            "source": None,
            "confidence": round(best_score, 3),
        }

    return {
        "answer": best_entry["answer"],
        "matched_question": best_entry["question"],
        "category": best_entry["category"],
        "safety_note": best_entry.get("safety_note") or None,
        "source": best_entry.get("source") or None,
        "confidence": round(best_score, 3),
    }
