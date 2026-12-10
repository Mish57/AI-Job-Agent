"""Authenticated dashboard endpoints for applicant review. No browser commands."""
import hashlib
import json
import sqlite3
import time
import uuid

from flask import Blueprint, current_app, g, jsonify, request
from itsdangerous import BadSignature, URLSafeTimedSerializer

import answer_memory
import applicant_context as kb
import llm_engine
from question_analyzer import classify, clean, suggest, valid_answer
from retrieval_engine import model
from screening_memory import fact_label, scope_context

ai = Blueprint("assistant", __name__, url_prefix="/api")


def payload():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("Send a JSON object.")
    return data


def database():
    return kb.database(g.dashboard.settings.directory)


def serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="screening-review-v1")


def snapshot(db):
    answer_memory.migrate(db)
    settings = g.dashboard.settings.load()
    state = dict(kb.knowledge(db), reuse=kb.preferences(db))
    rows = answer_memory.rows(db, g.user["id"])
    stamp = kb.fingerprint(settings,state)
    return settings,state,rows,stamp


def memory_version(rows, q, uses_memory):
    relevant = [(r["id"],r["updated"]) for r in rows if uses_memory or
                (r["normalized"] == " ".join(q["question"].casefold().split()) and r["context"] == q["context"])]
    return hashlib.sha256(json.dumps(relevant).encode()).hexdigest()


@ai.errorhandler(ValueError)
def invalid(error):
    return jsonify(error=str(error)), 409 if isinstance(error,kb.Stale) else 400


@ai.route("/knowledge-base", methods=["GET","PUT"])
def knowledge():
    with database() as db:
        if request.method == "PUT":
            data = payload()
            kb.update(db,data.get("facts"),data.get("consent"),data.get("revision"))
        return jsonify(categories=kb.CATEGORIES, **kb.knowledge(db))


@ai.route("/ai/reuse-settings", methods=["GET","PUT"])
def reuse_settings():
    with database() as db:
        if request.method == "PUT":
            kb.save_preferences(db, payload())
        return jsonify(kb.preferences(db))


@ai.get("/ai/status")
def status():
    with database() as db:
        consent = kb.knowledge(db)["consent"]
    try:
        semantic = model() is not None
    except Exception:
        current_app.logger.warning("Embedding initialization failed. Using keyword retrieval.")
        semantic = False
    return jsonify(**llm_engine.config(), consent=consent,
                   retrieval="MiniLM" if semantic else "Local keyword fallback")


@ai.post("/ai/test-connection")
def test_connection():
    with database() as db:
        consent = kb.knowledge(db)["consent"]
    try:
        response = llm_engine.generate(consent, "Return JSON with ok set to true.", {})
        if response.get("ok") is not True:
            raise llm_engine.Unavailable("invalid_response")
    except llm_engine.Unavailable as error:
        return jsonify(category=error.category, error=str(error)), 503
    current_app.logger.info("Gemini connection test succeeded.")
    return jsonify(message="Gemini connection successful.")


@ai.post("/ai/screening/analyze")
@ai.post("/ai/screening/suggest")
def screen():
    data = payload()
    q = classify(data)
    demo = data.get("local_demo") is True
    standalone = demo or data.get("integration") == "first_party_form"
    run = g.dashboard.runs
    with run.changed:
        attempt = (run.current_job or {}).get("attempt_id") if run.attempt and not standalone else None
        if data.get("attempt_id") is not None and data["attempt_id"] != attempt:
            raise kb.Stale("The application changed. Review the current questions.")
        job = (run.current_job or {}).get("job") or {}
        q["company"] = "Local demonstration" if demo else (job.get("company") if attempt else "") or q["context"]
        if demo:
            job_id = "local-demo"
        elif attempt:
            job_id = job.get("id") or attempt
        else:
            job_id = clean(data.get("job_id",""),120,True)
        q["job_context"] = json.dumps([job_id,q["company"].strip().casefold()],ensure_ascii=False) if job_id else ""
        q["context"] = ("Job " + job_id + " " + q["context"]).strip() if job_id else q["company"]
    def progress(message):
        with run.changed:
            run.ai_activity = message
            run._notify()
    with database() as db:
        settings,state,rows,stamp = snapshot(db)
    rules = state["reuse"]
    if data.get("automatic") is True and not rules["automatic"]:
        return jsonify(skipped=True)
    progress("Analyzing Question")
    # Keep legacy fingerprints strict; new approvals track relevant facts independently.
    eligible = []
    for row in rows:
        if row["fingerprint"] == kb.memory_fingerprint(settings,state,row["question"]):
            eligible.append({**row,"fingerprint":stamp})
        elif row["fingerprint"] == stamp:
            eligible.append(row)
    skills = []
    if settings.get("resume"):
        from job_context import DashboardResumeAnalyzer
        try:
            skills = DashboardResumeAnalyzer(g.dashboard.settings.resume_path(settings)).analyze()["top_skills"]
        except (ValueError,OSError):
            pass
    result = suggest(q,settings.get("profile",{}),state,eligible,stamp,skills,progress)
    known = result["source"] in {"Verified applicant fact","Exact memory match","Semantic memory match"}
    if known and data.get("automatic") is True:
        with database() as db:
            _,latest,latest_rows,revision = snapshot(db)
        if (revision != stamp or latest["reuse"] != rules or
                memory_version(latest_rows,q,True) != memory_version(rows,q,True)):
            raise kb.Stale("Applicant information changed during retrieval. Prepare the answer again.")
    with run.changed:
        current = (run.current_job or {}).get("attempt_id") if run.attempt and not standalone else None
        if current != attempt:
            raise kb.Stale("The active application changed. Prepare the question again.")
    progress("Answer ready" if known and rules["ask_only_unknown"] else
             "Waiting for Approval" if result["suggested_answer"] is not None else "Waiting for User Input")
    uses_memory = rules["memory"]
    q["category"] = result["category"]
    token = serializer().dumps(dict(user=g.user["id"], q=q, stamp=stamp, version=memory_version(rows,q,uses_memory),
                                    uses_memory=uses_memory, attempt=attempt, standalone=standalone, rules=rules,
                                    id=uuid.uuid4().hex, evidence=result["evidence"], suggestion=result["suggested_answer"]))
    return jsonify(**result, review_token=token, fact_category=fact_label(q["question"]),
                   auto_fill=known and rules["automatic"] and rules["ask_only_unknown"],
                   default_scope="job" if q["job_context"] else "company" if q["company"] else "general")


@ai.post("/ai/screening/approve")
@ai.post("/answer-memory")
def approve():
    data = payload()
    try:
        ticket = serializer().loads(clean(data.get("review_token"), 65000), max_age=1800)
    except BadSignature:
        raise kb.Stale("Expired or invalid review. Analyze the question again.") from None
    answer = clean(data.get("answer"),4000)
    if data.get("approved") is not True or not valid_answer(ticket["q"],answer):
        raise ValueError("Explicitly approve a valid answer for this field.")
    with database() as db:
        settings,state,rows,stamp = snapshot(db)
        version = memory_version(rows,ticket["q"],ticket["uses_memory"])
        run = g.dashboard.runs
        with run.changed:
            attempt = (run.current_job or {}).get("attempt_id") if run.attempt and not ticket.get("standalone") else None
            if (ticket["user"] != g.user["id"] or stamp != ticket["stamp"] or ticket["version"] != version
                    or ticket["attempt"] != attempt or ticket.get("rules") != state["reuse"]):
                raise kb.Stale("The applicant, memory or application changed. Analyze again.")
            db.execute("DELETE FROM approvals WHERE expires < ?", (int(time.time()),))
            try:
                db.execute("INSERT INTO approvals VALUES (?,?)",(ticket["id"],int(time.time())+1800))
            except sqlite3.IntegrityError:
                raise kb.Stale("This answer has already been approved.") from None
            save = request.path.endswith("/answer-memory") or data.get("save") is True
            q = ticket["q"]
            if data.get("confirm_fact") is True:
                category = fact_label(q["question"])
                if not category:
                    raise ValueError("This question has no unambiguous applicant fact.")
                kb.update(db,{**state["facts"],category:answer},state["consent"],state["revision"])
                state = kb.knowledge(db)
            if save:
                scope = data.get("scope", "job" if q["job_context"] else "company" if q["company"] else "general")
                context = scope_context(q, scope)
                evidence = ticket["evidence"] if ticket["suggestion"] == answer else ["Applicant correction"]
                answer_memory.save(db,g.user["id"],{**q,"scope":scope,"context":context},answer,evidence,
                                   kb.memory_fingerprint(settings,state,q["question"]))
            run.ai_activity = "Answer Saved" if save else "Answer approved"
            run._notify()
    return jsonify(message="Answer saved" if save else "Answer approved", answer=answer)


@ai.get("/answer-memory")
def memory():
    with database() as db:
        answer_memory.migrate(db)
        entries = answer_memory.rows(db,g.user["id"])
    return jsonify(answers=[{**{k:r[k] for k in ("id","question","category","answer","context","answer_type","scope")},
                             "updated":str(r["updated"])} for r in entries])


@ai.route("/answer-memory/<ident>", methods=["PUT","DELETE"])
def edit_memory(ident):
    data = payload()
    answer = clean(data.get("answer"),4000) if request.method == "PUT" else None
    if (not isinstance(data.get("updated"),str) or not data["updated"].isascii() or not data["updated"].isdigit()
            or len(data["updated"]) > 19 or int(data["updated"]) >= 2**63):
        raise ValueError("A valid memory version is required.")
    with database() as db:
        answer_memory.migrate(db)
        if answer is not None:
            row = db.execute("SELECT scope, context, question, answer_type, options FROM answers WHERE id=? AND user_id=?", (ident,g.user["id"])).fetchone()
            if row and not valid_answer({"answer_type":row["answer_type"],"options":json.loads(row["options"])}, answer):
                raise ValueError("Enter an answer matching the original field type and options.")
        stamp = kb.memory_fingerprint(g.dashboard.settings.load(),kb.knowledge(db),row["question"]) if answer is not None and row else None
        if answer is not None and row and data.get("make_general") is True:
            company = row["context"] if row["scope"] == "company" else json.loads(row["context"])[1] if row["scope"] == "job" else ""
            scope_context({"question":row["question"],"company":company},"general")
            try:
                db.execute("UPDATE answers SET scope='general',context='' WHERE id=? AND user_id=? AND updated=?",
                           (ident,g.user["id"],int(data["updated"])))
            except sqlite3.IntegrityError:
                raise kb.Stale("A general answer already exists. Review both entries before editing.") from None
        answer_memory.modify(db,g.user["id"],ident,int(data["updated"]),answer,stamp)
    return jsonify(message="Memory updated.")

