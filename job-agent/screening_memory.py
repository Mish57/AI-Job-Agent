"""Meaning and scope checks for previously approved screening answers."""
import json
import re
import time
import unicodedata

import llm_engine
from retrieval_engine import retrieve


def wording(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    return " ".join(text.strip().rstrip(" *?:.!").split())


# Full matches deliberately exclude extra conditions, countries, units and compound questions.
FACT_LABELS = {
    "Current location": (r"(?:what(?: is|'s) your )?(?:current|present) (?:location|city)(?: of residence)?",
                         r"where (?:are you (?:currently |presently )?based|do you (?:currently |presently )?(?:live|reside))",
                         r"(?:which|what) city do you (?:currently )?(?:live|reside) in"),
    "Preferred locations": (r"(?:what is your )?preferred (?:job |work )?location", r"where would you prefer to work"),
    "Relocation": (r"(?:what are your )?relocation preferences",),
    "Education": (r"(?:what is your )?(?:highest educational qualification|highest level of education)",),
    "Graduation year": (r"(?:what is your )?graduation year", r"(?:in )?what year did you graduate"),
    "Technical skills": (r"(?:(?:list|what are) your )?technical skills",),
    "Professional experience": (r"(?:describe your )?professional experience",),
    "Expected salary": (r"(?:what is your )?expected salary",),
    "Notice period": (r"(?:what is your )?notice period",),
    "Availability": (r"(?:what is your )?availability to start", r"when (?:can|could) you start"),
    "Work authorization": (r"(?:describe your )?work authorization status",),
}


def fact_label(question):
    text = wording(question)
    return next((label for label, patterns in FACT_LABELS.items()
                 if any(re.fullmatch(pattern, text) for pattern in patterns)), None)


def equivalent_form(question):
    """Substitute grammatical paraphrases while retaining every content word and qualifier."""
    text = wording(question)
    for pattern, replacement in (
        (r"^are you able to ", "can you "), (r"^are you willing to ", "would you agree to "),
        (r"^how many years of professional experience ", "how many years of work experience "),
        (r"^what is the number of ", "how many "),
    ):
        text = re.sub(pattern,replacement,text)
    return text


def scope_context(q, scope):
    if scope == "general":
        text = wording(q["question"])
        company = wording(q.get("company") or "")
        names_company = company and re.search(r"\b" + re.escape(company) + r"\b",text)
        if names_company or re.search(r"\b(?:this|our|your company|the company|the role|the position|here|joining us|work for us)\b", text):
            raise ValueError("Choose a company or job scope for this question.")
        return ""
    if scope == "company" and q.get("company"):
        return q["company"]
    if scope == "job" and q.get("job_context"):
        return q["job_context"]
    raise ValueError("This scope requires a matching company or job identifier.")


def compatible(q, row):
    old_type, new_type = row["answer_type"], q["answer_type"]
    texts = {"short_text", "long_text"}
    options = json.loads(row["options"])
    if options or q["options"]:
        return (old_type == new_type or {old_type,new_type} <= {"single_choice","yes_no"}) and set(options) == set(q["options"])
    return old_type == new_type or {old_type,new_type} <= texts


def in_scope(q, row):
    scope = row["scope"]
    if scope == "job":
        return bool(q.get("job_context")) and row["context"] == q["job_context"]
    if scope == "legacy_job":
        return bool(q.get("job_context")) and wording(q["context"]) == wording(row["context"])
    if scope == "legacy":
        # Explicitly unscoped old records with a recognized applicant fact are portable.
        return bool(fact_label(row["question"])) or not q["context"]
    try:
        return scope_context(q, scope).strip().casefold() == row["context"].strip().casefold()
    except ValueError:
        return False


def signature(text):
    # Preserve polarity, numeric/currency qualifiers and unit/time constraints.
    text = wording(text)
    negative = bool(re.search(r"\b(?:not|never|no|without|uncomfortable|unable|unwilling|unavailable|cannot)\b|n't\b", text))
    qualifiers = re.findall(r"[$€£₹]|\d+(?:[.,]\d+)*|\b(?:usd|inr|eur|gbp|years?|months?|weeks?|days?|hours?|annual|monthly|hourly|gross|net|previous|future|required|preferred)\b", text)
    return negative, sorted(qualifiers)


def recent(row, stamp):
    return row["fingerprint"] == stamp and 0 <= time.time_ns() - row["updated"] <= 90*86400*10**9


def opposite_evidence(q, rows, stamp):
    # These binary questions can inform a polarity-sensitive suggestion, subject to review.
    target = wording(q["question"])
    match = re.fullmatch(r"are you (un)?comfortable (.+)",target)
    if not match or set(q["options"]) != {"Yes","No"}:
        return []
    opposite = "are you " + ("comfortable " if match[1] else "uncomfortable ") + match[2]
    return [r for r in rows if wording(r["question"]) == opposite and recent(r,stamp)
            and in_scope(q,r) and compatible(q,r) and r["answer"] in {"Yes","No"}]


def recall(q, rows, stamp, rules, consent, valid_answer):
    """Return (answer, source, explanation), or None to try applicant evidence."""
    fresh = [r for r in rows if recent(r,stamp) and in_scope(q,r)]
    target = wording(q["question"])
    intent = fact_label(target)
    exact = [r for r in fresh if wording(r["question"]) == target]
    aliases = [r for r in fresh if r not in exact and (
        (intent and fact_label(r["question"]) == intent) or equivalent_form(r["question"]) == equivalent_form(target))]
    def resolved(matches, source):
        if len({wording(r["answer"]) for r in matches}) != 1:
            return None, "Manual user input", "Approved answers conflict. Review or correct your saved information."
        eligible = [r for r in matches if compatible(q,r) and valid_answer(q,r["answer"])]
        if not eligible:
            return None, "Manual user input", "The saved answer has different options, units or field type."
        return eligible[0]["answer"], source, ("Approved for this context." if source == "Exact memory match"
                                              else "Equivalent to a previously approved question.")
    if exact:
        opposites = opposite_evidence(q,fresh,stamp)
        if any(old["answer"] == same["answer"] for old in opposites for same in exact):
            return None, "Manual user input", "Conflicting approvals for opposite questions. Review your saved answers."
        return resolved(exact + aliases, "Exact memory match")
    if not rules["semantic"]:
        return None
    if aliases:
        return resolved(aliases, "Semantic memory match")
    if not consent or not rules["gemini"]:
        return None
    # Rank with local embeddings when available, otherwise use keyword candidates.
    # Neither ranking nor an answer generator can authorize reuse by itself.
    candidates = [r for r in fresh if compatible(q,r) and valid_answer(q,r["answer"])
                  and signature(target) == signature(r["question"])
                  and not (intent and fact_label(r["question"]) not in (None,intent))]
    records = [{"source":"Approved question","text":r["question"],"row":i} for i,r in enumerate(candidates)]
    ranked = retrieve(q["question"], records, limit=9)
    if not ranked and len(records) <= 8:
        ranked = records
    if not ranked or len(ranked)>8:
        return None
    try:
        result = llm_engine.generate(consent,
            "Compare each indexed question to the target. Return JSON {equivalent:[indices]}. "
            "Include only identical requests for the same fact, entity, polarity, timeframe, location, "
            "units and constraints, where the same answer necessarily applies both ways. Exclude uncertainty.",
            {"target":q["question"],"questions":{str(i):r["text"] for i,r in enumerate(ranked)}})
    except llm_engine.Unavailable:
        return None
    indices = result.get("equivalent")
    if not isinstance(indices,list) or not indices or not all(type(i) is int and 0 <= i < len(ranked) for i in indices):
        return None
    matches = [candidates[ranked[i]["row"]] for i in indices]
    answer, source, reason = resolved(matches, "Semantic memory match")
    if answer is None:
        return answer, source, reason
    try:
        check = llm_engine.generate(consent,
            "Check the approved answer against both the original and target questions. Return JSON "
            "{supported:boolean}. Require identical meaning, scope, units, options, polarity, and an "
            "answer fully supported by the applicant's approval. Reject uncertainty or conflicting evidence.",
            {"target":q["question"],"options":q["options"],"approved":[{"question":r["question"],"answer":r["answer"]} for r in matches]})
    except llm_engine.Unavailable:
        return None
    return (answer, source, reason) if check.get("supported") is True else None

