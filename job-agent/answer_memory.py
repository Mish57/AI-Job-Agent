"""Scoped approved answers. Knowledge and applicant changes invalidate automatic recall."""
import json
import time
import uuid

from applicant_context import Stale
from retrieval_engine import embeddings, normalize


def migrate(db):
    db.execute("CREATE TABLE IF NOT EXISTS approvals (id TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
    columns = {column[1] for column in db.execute("PRAGMA table_info(answers)")}
    if "scope" in columns:
        return
    # database() holds a write transaction, including DDL and copying all legacy IDs.
    if columns:
        db.execute("ALTER TABLE answers RENAME TO legacy_answers")
    db.execute("""CREATE TABLE answers (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL, question TEXT NOT NULL, normalized TEXT NOT NULL,
        answer TEXT NOT NULL, category TEXT NOT NULL, answer_type TEXT NOT NULL, context TEXT NOT NULL,
        evidence TEXT NOT NULL, embedding TEXT, created INTEGER NOT NULL, updated INTEGER NOT NULL,
        fingerprint TEXT NOT NULL, options TEXT NOT NULL, scope TEXT NOT NULL,
        UNIQUE(user_id,normalized,answer_type,scope,context))""")
    if columns:
        options = "options" if "options" in columns else "'[]'"
        db.execute(f"""INSERT INTO answers SELECT id,user_id,question,normalized,answer,category,answer_type,
            context,evidence,embedding,created,updated,fingerprint,{options},
            CASE WHEN context LIKE 'Job %' THEN 'legacy_job' WHEN context != '' THEN 'company' ELSE 'legacy' END
            FROM legacy_answers""")
        db.execute("DROP TABLE legacy_answers")


def rows(db, user):
    return [dict(row) for row in db.execute("SELECT * FROM answers WHERE user_id=? ORDER BY updated DESC", (user,))]


def save(db, user, q, answer, evidence, stamp):
    now = time.time_ns()
    vector = embeddings([q["question"]])
    db.execute("""INSERT INTO answers VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(user_id,normalized,answer_type,scope,context) DO UPDATE SET
        answer=excluded.answer,evidence=excluded.evidence,embedding=excluded.embedding,
        updated=excluded.updated,fingerprint=excluded.fingerprint,options=excluded.options""",
        (uuid.uuid4().hex, user, q["question"], normalize(q["question"]), answer, q["category"],
         q["answer_type"], q["context"], json.dumps(evidence), json.dumps(vector[0]) if vector else None,
         now, now, stamp,json.dumps(q["options"]), q["scope"]))


def modify(db, user, ident, version, answer=None, stamp=None):
    if answer is None:
        result = db.execute("DELETE FROM answers WHERE id=? AND user_id=? AND updated=?", (ident,user,version))
    else:
        result = db.execute("UPDATE answers SET answer=?, updated=?, evidence=?,fingerprint=? WHERE id=? AND user_id=? AND updated=?",
                            (answer,time.time_ns(),'["Applicant correction"]',stamp,ident,user,version))
    if not result.rowcount:
        raise Stale("This memory changed or is unavailable. Refresh and try again.")

