import re

import llm_engine
from applicant_context import documents, REUSE_DEFAULTS
from screening_memory import fact_label, opposite_evidence, recall
from applier import JobApplier
from retrieval_engine import normalize, retrieve

TYPES = {"yes_no", "number", "single_choice", "multiple_choice", "short_text", "long_text"}
TOPICS = {"Relocation": r"relocat|moving to|move to", "Expected salary": r"salary|compensation",
          "Professional experience": r"years|experience", "Work authorization": r"authoriz|sponsor",
          "Notice period": r"notice period", "Independent work": r"independen|defined tasks",
          "Communication": r"presenting|communicat", "Technical skills": r"develop|integrat|implement",
          "Education":r"degree|graduat|university", "Leadership":r"leadership|manage a team",
          "Teamwork":r"collaborat|teamwork", "Remote work":r"remote|hybrid"}


def clean(value, maximum, optional=False):
    if not isinstance(value, str) or len(value) > maximum or (not optional and not value.strip()):
        raise ValueError("Enter text within the allowed length.")
    return value.strip()


def classify(data):
    question = clean(data.get("question"), 1500)
    options = data.get("options", [])
    if not isinstance(options, list) or len(options) > 40:
        raise ValueError("Provide up to 40 answer options.")
    options = [clean(v, 200) for v in options]
    if len(set(options)) != len(options):
        raise ValueError("Remove duplicate options.")
    kind = data.get("answer_type", "auto")
    if kind == "auto":
        if options:
            kind = "single_choice"
        elif re.match(r"(how many|number of|years of)", question, re.I):
            kind = "number"
        elif re.match(r"(are|have|can|do|would|will|is|did)\b", question, re.I):
            kind = "yes_no"
        else:
            kind = "long_text"
    if not isinstance(kind,str) or kind not in TYPES:
        raise ValueError("Choose a supported answer type.")
    if kind == "yes_no" and not options:
        options = ["Yes", "No"]
    if options and kind in {"number","short_text","long_text"}:
        raise ValueError("Select a choice field type for a question with options.")
    if kind in {"single_choice","multiple_choice"} and not options:
        raise ValueError("Enter the available options.")
    category = next((c for c,p in TOPICS.items() if re.search(p,question,re.I)), "Other")
    return dict(question=question, category=category, answer_type=kind, options=options,
                context=clean(data.get("context", ""), 300, True))


def valid_answer(q, answer):
    if not isinstance(answer, str) or not 0 < len(answer.strip()) <= 4000:
        return False
    if q["answer_type"] == "number":
        return bool(re.fullmatch(r"\d+(?:\.\d+)?", answer))
    if q["options"]:
        values = answer.splitlines() if q["answer_type"] == "multiple_choice" else [answer]
        return len(values) == len(set(values)) and all(v in q["options"] for v in values)
    return True


def suggest(q, profile, state, memories, stamp, resume_skills, progress=lambda _: None):
    def result(answer=None, evidence=(), reason="Confirm the missing applicant information or enter an answer.", meaning=None, source=None):
        return {**q, "source": source or ("Verified applicant fact" if answer is not None else "Manual user input"), "meaning": meaning or q["question"], "suggested_answer": answer, "evidence": list(evidence),
                "status": "review_required" if answer is not None else "information_required",
                "ambiguous": answer is None, "missing_information": reason if answer is None else "", "reason": reason}

    question = normalize(q["question"])
    if q["answer_type"] == "number" and profile and re.fullmatch(
            r"(?:how many years of (?:professional|work) experience do you (?:currently )?have(?: (?:with|in) [\w .+#/-]+)?|years of professional experience)\??", question):
        years, _ = JobApplier._experience_answer(q["question"], {
            "fresher": profile.get("experience_level") == "fresher", "total_years": profile.get("total_years"),
            "domain_years": {r["domain"]:r["years"] for r in profile.get("domains", [])}})
        if years is not None and valid_answer(q, str(years)):
            return result(str(years), ["Saved professional experience profile"], "Verified professional years.")
    field = {"first name":"first_name","last name":"last_name","email address":"email","phone number":"phone"}.get(question.rstrip("?"))
    if field and valid_answer(q, profile.get(field)):
        return result(profile[field], ["Saved applicant profile"], "Exact profile field.")
    rules = state.get("reuse", REUSE_DEFAULTS)
    label = fact_label(question) or ("Employment status" if question.rstrip("?") == "current employment status" else None)
    value = state["facts"].get(label)
    if value:
        if valid_answer(q,value) and ("\n" not in value or label == "Technical skills"):
            return result(value,[label + ": " + value],"Exact confirmed applicant fact.")
        return result(reason="Review the confirmed fact and the field's required format.")
    if rules["memory"]:
        match = recall(q, memories, stamp, rules, state["consent"], valid_answer)
        if match:
            answer, source, reason = match
            return result(answer, ["Applicant-approved answer"] if answer is not None else [], reason, source=source)
    if not rules["gemini"]:
        return result(reason="No applicable verified answer. Enter the answer or update your facts.")
    facts = state["facts"]
    location_labels = {"Current location","Preferred locations","Relocation"}
    if label in location_labels:
        facts = {k:v for k,v in facts.items() if k not in location_labels or k == label}
    records = documents(facts)
    if rules["memory"] and rules["semantic"] and state["consent"]:
        records.extend({"source":"Prior answer","text":r["question"] + " — " + r["answer"],"verified":True}
                       for r in opposite_evidence(q,memories,stamp))
    for domain in profile.get("domains", []):
        records.append({"source":"Confirmed professional years", "text":f"{domain['domain']}: {domain['years']} professional years", "verified":True})
    if profile.get("total_years") not in (None,""):
        records.append({"source":"Total professional experience", "text":str(profile["total_years"])+" total professional years", "verified":True})
    progress("Retrieving Knowledge")
    records.extend({"source":"Unconfirmed resume keyword", "text":s, "verified":False} for s in resume_skills)
    evidence = retrieve(q["question"], records)
    verified = [r for r in evidence if r["verified"]]
    if not verified:
        return result(reason="No relevant confirmed evidence. Add a verified fact or clarify the answer.")
    instruction = ("Return JSON {answer:string|null, citations:[integer], meaning:string, category:string}. Use only indexed verified evidence. "
        "Each citation must support the complete answer. Check polarity, time, location, employer, scope, "
        "contradictions and experience type. Related previous answers do not establish changed circumstances. "
        "Company-specific answers apply only there. A general geographic preference can cover an included city. "
        "If ambiguous or incomplete return null. Match options exactly. For checkboxes separate choices with newlines.")
    try:
        progress("Generating Suggestion" if state["consent"] and llm_engine.config()["enabled"] else "Waiting for User Input")
        proposal = llm_engine.generate(state["consent"], instruction, {"question":q, "evidence":verified,
            "unconfirmed_resume_keywords":[r["text"] for r in evidence if not r["verified"]]})
        answer, ids = proposal.get("answer"), proposal.get("citations")
        if not valid_answer(q, answer) or not isinstance(ids,list) or not ids or not all(type(i) is int and 0 <= i < len(verified) for i in ids):
            return result()
        cited = [verified[i] for i in dict.fromkeys(ids)]
        verdict = llm_engine.generate(state["consent"],
            "Independently check that every claim follows from evidence, the question's polarity, location, time, units and options. "
            "Conflicting, ambiguous, incomplete, or different scope means false. Return JSON {supported:boolean}.",
            {"question":q, "answer":answer, "evidence":verified, "citations":ids})
        if verdict.get("supported") is not True:
            return result()
        suggestion = result(answer, [r["source"] + ": " + r["text"] for r in cited],
                      "Model suggestion checked against retrieved evidence. Confirm its interpretation.",
                      clean(proposal.get("meaning", q["question"]),1500), source="Gemini suggestion")
        if q["category"] == "Other" and isinstance(proposal.get("category"),str):
            suggestion["category"] = clean(proposal["category"],80)
        return suggestion
    except llm_engine.Unavailable as error:
        return result(evidence=[r["source"] + ": " + r["text"] for r in verified],
                      reason=f"{error} Review the retrieved facts and enter your answer.")
    except ValueError:
        return result(evidence=[r["source"] + ": " + r["text"] for r in verified],
                      reason="Cloud suggestion unavailable. Review the retrieved facts and enter your answer.")

