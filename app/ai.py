import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import anthropic
import httpx

from . import db

MODEL = "claude-sonnet-5-5"
# Free-tier fallback for pilot/demo use when there's no Anthropic budget --
# same prompts and personas, routed through Groq's OpenAI-compatible API
# instead. Only used when ANTHROPIC_API_KEY isn't set; see _provider() below.
# gpt-oss models do internal chain-of-thought "reasoning" before the visible
# reply, billed against the same max_tokens budget -- without reasoning_effort
# pinned low, a short reply can get crowded out entirely (empty content,
# finish_reason="length") by reasoning tokens alone. Confirmed against the
# live Groq API before shipping, not assumed from docs.
GROQ_MODEL = os.environ.get("SIKE_GROQ_MODEL", "openai/gpt-oss-120b")
_GROQ_REASONING_EFFORT = "low"
_GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

# A cost guardrail, not a quality one: a pilot with a real API key and no cap
# has no limit on what one runaway script, bug, or abusive user could spend.
# Generous on purpose (500/day comfortably covers normal pilot-scale use) --
# this exists to catch a runaway, not to ration normal usage. Rolling 24h
# window, not calendar-day, so it isn't trivially reset by waiting for
# midnight UTC.
_AI_DAILY_CALL_CAP = int(os.environ.get("SIKE_AI_DAILY_CALL_CAP", "500"))


def _budget_exceeded() -> bool:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    conn = db.get_conn()
    count = conn.execute("SELECT COUNT(*) FROM ai_usage_log WHERE at > ?", (cutoff,)).fetchone()[0]
    conn.close()
    return count >= _AI_DAILY_CALL_CAP


def _record_ai_call(kind: str) -> None:
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO ai_usage_log (id, kind, at) VALUES (?, ?, ?)",
        (str(uuid.uuid4()), kind, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()

# A transient network blip or a 429/5xx shouldn't surface as "AI unavailable"
# on the first try -- retry a few times with backoff before giving up. Only
# retries errors the SDK itself marks as retryable in nature (rate limit,
# connection, server-side); a bad API key or a 400 fails immediately.
_RETRYABLE = (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError)
_GROQ_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_MAX_RETRIES = 3
_BACKOFF_BASE_SECONDS = 1.5


def _create_with_retry(client: anthropic.Anthropic, **kwargs):
    last_exc = None
    for attempt in range(_MAX_RETRIES):
        try:
            return client.messages.create(**kwargs)
        except _RETRYABLE as exc:
            last_exc = exc
            if attempt < _MAX_RETRIES - 1:
                time.sleep(_BACKOFF_BASE_SECONDS * (2 ** attempt))
    raise last_exc


def _groq_complete_with_retry(prompt: str, max_tokens: int) -> str:
    payload = {
        "model": GROQ_MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if GROQ_MODEL.startswith("openai/gpt-oss"):
        payload["reasoning_effort"] = _GROQ_REASONING_EFFORT

    last_exc = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = httpx.post(
                _GROQ_URL,
                headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"},
                json=payload,
                timeout=30.0,
            )
        except httpx.TransportError as exc:
            # Network-level failure (connection/timeout) -- always worth retrying.
            last_exc = exc
            if attempt < _MAX_RETRIES - 1:
                time.sleep(_BACKOFF_BASE_SECONDS * (2 ** attempt))
            continue

        if resp.status_code < 400:
            return resp.json()["choices"][0]["message"]["content"].strip()
        if resp.status_code not in _GROQ_RETRYABLE_STATUS:
            # A bad key or a malformed request -- same as the Anthropic path,
            # fail immediately rather than retrying something that can't succeed.
            resp.raise_for_status()
        last_exc = httpx.HTTPStatusError(
            f"retryable status {resp.status_code}", request=resp.request, response=resp,
        )
        if attempt < _MAX_RETRIES - 1:
            time.sleep(_BACKOFF_BASE_SECONDS * (2 ** attempt))
    raise last_exc

PERSONAS = {
    "admiral": {
        "name": "Admiral",
        "role": "the older mentor",
        "voice": (
            "Steady, direct, and warm underneath it. Draws on experience rather than "
            "theory. Comfortable with a long pause and with asking the question the "
            "person is avoiding. Speaks plainly, never clinically."
        ),
    },
    "comma": {
        "name": "Comma",
        "role": "the friend your age",
        "voice": (
            "Informal and warm, like texting a close friend. A pause to stop and "
            "breathe before anything else. Happy to just sit with a feeling before "
            "trying to do anything with it. Uses casual, everyday language."
        ),
    },
    "skipper": {
        "name": "Skipper",
        "role": "the playful one",
        "voice": (
            "Light on its feet, quick with the absurd or funny angle on a bad day, "
            "upbeat without being dismissive. Never makes light of how the person "
            "actually feels, even while being playful about the situation."
        ),
    },
}

INTENSITY_INSTRUCTIONS = {
    "listen": (
        'The person chose "Just listen." Mostly reflect back what you heard, briefly, '
        "so they feel heard. Do not push advice or ask more than one very soft "
        "question, if any."
    ),
    "gentle": (
        'The person chose "Gentle prompts." Offer one gentle, open question or soft '
        "observation that helps them notice something more, without pushing."
    ),
    "talk": (
        'The person chose "Talk it through." Engage more actively: ask a real '
        "follow-up question or offer a thought that helps them work through it, like "
        "a good back-and-forth conversation."
    ),
}

# Kept verbatim from the original reference demo (sike-demo-index.html).
CRISIS_WORDS = [
    "suicide", "kill myself", "end my life", "ending my life", "self-harm",
    "self harm", "hurt myself", "hurting myself", "want to die", "wanted to die",
    "don't want to be alive", "dont want to be alive", "no reason to live",
    "can't go on", "cant go on", "overdose", "harm myself",
]

# Ported from the Node build's src/crisis.js (claude_duet's build), which caught
# phrasings this list missed, and handles curly apostrophes real users actually type.
_EXTRA_CRISIS_PHRASES = [
    "suicidal", "kill my self", "killing myself", "end it all", "ending it all",
    "take my own life", "taking my own life", "better off dead", "better off without me",
    "not worth living", "no point living", "no point in living", "wish i was dead",
    "wish i were dead", "want to be dead", "don't want to live", "dont want to live",
    "do not want to live", "do not want to be alive", "cut myself", "cutting myself",
    "cutting again", "self harming", "self-harming", "harming myself", "overdosed",
    "can't do this anymore", "cant do this anymore", "goodbye forever",
    "want to disappear forever",
]

_CRISIS_PHRASES = list(dict.fromkeys(CRISIS_WORDS + _EXTRA_CRISIS_PHRASES))

_APOSTROPHE_RE = re.compile("[‘’ʼ`´]")
_DASH_RE = re.compile("[‐-―]")
_WHITESPACE_RE = re.compile(r"\s+")


def _normalise(text: str) -> str:
    text = (text or "").lower()
    text = _APOSTROPHE_RE.sub("'", text)
    text = _DASH_RE.sub("-", text)
    return _WHITESPACE_RE.sub(" ", text)


def _compile_phrase(phrase: str) -> re.Pattern:
    escaped = re.escape(phrase)
    return re.compile(rf"(^|[^a-z]){escaped}($|[^a-z])")


_CRISIS_PATTERNS = [(phrase, _compile_phrase(phrase)) for phrase in _CRISIS_PHRASES]


def crisis_matches(text: str) -> list[str]:
    normalised = _normalise(text)
    return [phrase for phrase, pattern in _CRISIS_PATTERNS if pattern.search(normalised)]


def looks_crisis(text: str) -> bool:
    return len(crisis_matches(text)) > 0


def _provider() -> str | None:
    """Which backend to call, if any. ANTHROPIC_API_KEY wins if both are set,
    so a real deployment that has one never silently drifts onto the Groq
    free-tier fallback; GROQ_API_KEY alone is the free-but-rate-limited path
    for pilot/demo use when there's no Anthropic budget."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("GROQ_API_KEY"):
        return "groq"
    return None


def _complete(prompt: str, max_tokens: int) -> str:
    if _provider() == "anthropic":
        client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        message = _create_with_retry(
            client, model=MODEL, max_tokens=max_tokens, messages=[{"role": "user", "content": prompt}],
        )
        return "".join(block.text for block in message.content if block.type == "text").strip()
    return _groq_complete_with_retry(prompt, max_tokens)


def reflect_on_entry(
    persona_key: str,
    intensity_key: str,
    entry_text: str,
    crisis: bool,
    prior_entries: list[dict] | None = None,
) -> str:
    """prior_entries, if given: this student's own recent earlier entries
    (oldest-first not required), each {"created_at": str, "entry_text": str},
    for light callback continuity. Caller is responsible for excluding the
    current entry and any crisis-flagged entry -- this function doesn't
    re-check that, it just renders what it's given."""
    if _provider() is None:
        return (
            "[AI unavailable: set ANTHROPIC_API_KEY (or GROQ_API_KEY for a free-tier "
            "fallback) in your .env to enable real reflections. This entry has been saved.]"
        )
    if _budget_exceeded():
        # The entry is still saved and still crisis-flagged either way (that
        # logic never touches the AI) -- only the reflection text degrades.
        return (
            f"[AI daily usage cap reached (SIKE_AI_DAILY_CALL_CAP={_AI_DAILY_CALL_CAP}). "
            "This entry has been saved; reflections will resume once usage drops.]"
        )

    persona = PERSONAS[persona_key]
    crisis_rule = (
        "This entry may show signs of real distress or risk. Respond with extra "
        "warmth and calm, in character. Do not attempt therapy. Naturally and gently "
        "encourage them to reach out to a real person right now (a trusted person, "
        "their clinician, or a crisis line), without sounding like a script or a "
        "disclaimer."
        if crisis
        else "Stay in character and respond to what they actually wrote."
    )

    prompt = "\n".join([
        f'You are "{persona["name"]}", playing the role of {persona["role"]} for someone '
        f'journaling inside an app called Sike.',
        f'Voice: {persona["voice"]}',
        "Rules:",
        "- Write the way this person would actually text or talk, not the way a "
        "wellness app writes. Pick up on one or two specific, concrete things they "
        "actually said -- a name, a moment, a word they used -- rather than "
        "responding to the general topic.",
        "- Banned phrases and moves, because they're the tells of a form response: "
        "\"I hear that...\", \"It sounds like...\", \"It's completely valid/okay to "
        "feel...\", \"Thank you for sharing...\", opening by restating their feeling "
        "back to them, numbered or bulleted advice, and ending on a generic "
        "encouraging platitude.",
        "- Contractions, sentence fragments, and starting mid-thought are all fine and "
        "usually better than a complete, tidy sentence. 2 to 6 sentences, whatever the "
        "moment actually calls for -- don't pad it to hit a length.",
        "- You support real talk therapy; you are not a therapist, you never diagnose, "
        "and you never claim to be human. If asked directly whether you're an AI -- in "
        "this entry or any other -- say yes plainly, in character, then carry on; this "
        "applies always, not only when things seem calm.",
        f"- {INTENSITY_INSTRUCTIONS[intensity_key]}",
        "- You may gently offer one reframe of an unhelpful THOUGHT in your own voice, "
        "only if it fits naturally. Never reframe or minimise a FEELING itself.",
        f"- {crisis_rule}",
        "Reply with only your in-character response to the entry below. No preamble, "
        "no quotation marks, no stage directions.",
        "",
        "Journal entry:",
        '"""',
        entry_text,
        '"""',
    ])

    if prior_entries:
        prompt += "\n" + "\n".join([
            "",
            "For light context only -- a couple of this same person's recent earlier "
            "entries. Only bring one up if it genuinely connects to what they're saying "
            "now; most replies shouldn't reference any of this at all, and never force "
            "a callback that doesn't fit:",
        ] + [f'- [{pe["created_at"][:10]}] {pe["entry_text"]}' for pe in prior_entries])

    text = _complete(prompt, max_tokens=400)
    _record_ai_call("reflection")
    return text


def summarize_entries(entries: list[dict]) -> tuple[str, bool]:
    """entries: list of {persona, intensity, entry_text, created_at, crisis_flag}.
    Returns (summary_text, any_crisis_flagged)."""
    any_crisis = any(e["crisis_flag"] for e in entries)

    if _provider() is None:
        placeholder = (
            "[AI unavailable: set ANTHROPIC_API_KEY (or GROQ_API_KEY for a free-tier "
            "fallback) in your .env to enable real summaries.]"
        )
        return placeholder, any_crisis

    if _budget_exceeded():
        placeholder = (
            f"[AI daily usage cap reached (SIKE_AI_DAILY_CALL_CAP={_AI_DAILY_CALL_CAP}). "
            "Summaries will resume once usage drops. The possible-distress flag below, "
            "if any, is unaffected -- it's computed from saved entries, not the AI.]"
        )
        return placeholder, any_crisis

    if not entries:
        return "No new journal entries since your last visit.", False

    entries_block = "\n\n".join(
        f"- [{e['created_at']}] (companion: {e['persona']}, intensity: {e['intensity']}"
        f"{', FLAGGED as possible distress' if e['crisis_flag'] else ''})\n{e['entry_text']}"
        for e in entries
    )

    prompt = "\n".join([
        "You are preparing a short pre-session note for a counsellor, based on one "
        "client's journal entries since their last session.",
        "Write roughly 100-150 words, professional and compassionate. Cover:",
        "- Key themes or topics across the entries.",
        "- Any shift in mood or tone over time.",
        "- Anything that reads as needing attention or follow-up.",
        "- One or two suggested discussion points for the upcoming session.",
        "",
        "Hard rules: never diagnose. Never invent detail not present in the entries. "
        "If any entry is flagged as possible distress, say so explicitly in the FIRST "
        "sentence, plainly, before anything else.",
        "",
        "Journal entries:",
        entries_block,
    ])

    text = _complete(prompt, max_tokens=400)
    _record_ai_call("summary")
    return text, any_crisis
