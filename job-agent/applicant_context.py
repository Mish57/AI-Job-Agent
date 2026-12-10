"""Applicant-confirmed facts and cloud consent, stored beside one user's settings."""
import hashlib
import json
import sqlite3
from contextlib import contextmanager

CATEGORIES = ("Personal information", "Education", "Graduation year", "Technical skills",
              "Professional experience", "Internships", "Academic projects", "Personal projects",
              "Certifications", "Achievements", "Technologies", "Employment status", "Notice period",
              "Expected salary", "Preferred locations", "Relocation", "Remote work", "Communication",
              "Leadership", "Teamwork", "Independent work", "Work authorization", "Current location", "Availability")


REUSE_DEFAULTS = dict(automatic=True, memory=True, semantic=True, gemini=True,
                     ask_only_unknown=True, save_default=False)

def preferences(db):
    db.execute("CREATE TABLE IF NOT EXISTS reuse_settings (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
    row = db.execute("SELECT value FROM reuse_settings WHERE id=1").fetchone()
    return {**REUSE_DEFAULTS, **(json.loads(row[0]) if row else {})}


def save_preferences(db, values):
    if not isinstance(values, dict) or values.keys() != REUSE_DEFAULTS.keys() or any(type(v) is not bool for v in values.values()):
        raise ValueError("Provide all six answer reuse settings.")
    preferences(db)
    db.execute("INSERT OR REPLACE INTO reuse_settings VALUES (1,?)", (json.dumps(values),))


@contextmanager
def database(directory):
    db = sqlite3.connect(directory / "assistant.sqlite3", timeout=5)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS knowledge (
                id INTEGER PRIMARY KEY CHECK(id=1), facts TEXT NOT NULL, consent INTEGER NOT NULL,
                revision INTEGER NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO knowledge VALUES (1, '{}', 0, 0)")
            yield db
    finally:
        db.close()


def knowledge(db):
    row = db.execute("SELECT * FROM knowledge WHERE id=1").fetchone()
    return dict(facts=json.loads(row["facts"]), consent=bool(row["consent"]), revision=row["revision"])


def update(db, facts, consent, revision):
    if (not isinstance(facts, dict) or type(consent) is not bool or type(revision) is not int
            or any(k not in CATEGORIES or not isinstance(v, str) or len(v) > 3000
                   or len(v.splitlines()) > 50 for k, v in facts.items())):
        raise ValueError("Invalid facts, consent or revision.")
    changed = db.execute("UPDATE knowledge SET facts=?, consent=?, revision=revision+1 WHERE id=1 AND revision=?",
                         (json.dumps({k: v.strip() for k, v in facts.items() if v.strip()}), consent, revision))
    if not changed.rowcount:
        raise Stale("Applicant knowledge changed. Reload before saving.")


class Stale(ValueError):
    pass


def fingerprint(settings, state):
    data = (settings.get("profile"), settings.get("resume"), state["revision"])
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def documents(facts):
    return [{"source": category, "text": line.strip(), "verified": True}
            for category, value in facts.items() for line in value.splitlines() if line.strip()]


def memory_fingerprint(settings, state, question):
    from screening_memory import fact_label
    label = fact_label(question)
    facts = state["facts"]
    relevant = facts.get(label) if label else facts
    data = (settings.get("profile"), settings.get("resume"), relevant)
    return "v2:" + hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
