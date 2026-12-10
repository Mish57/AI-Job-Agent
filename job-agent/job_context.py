"""Match the open application to a locally supplied, authorized job record.

Set LINKEDIN_AGENT_AUTHORIZED_JOB_DIR to a directory maintained by a permitted
source. Each <LinkedIn job ID>.json record has id, url, company, title, location,
and description. The worker only reads the record for the ID selected in Chromium.
"""
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from analyzer import ResumeAnalyzer
from cover_letter import CoverLetterGenerator


JOB_ID = re.compile(r"[0-9]{1,20}")
JOB_PATH = re.compile(r"/jobs/view/(?:[\w-]+-)?([0-9]{1,20})/?")
MISSING_METADATA = "Authorized job details are unavailable. The application will continue in Chromium."
REVIEWED_LETTER_FILE = "reviewed-letter.json"


class UnreadableResume(ValueError):
    pass


class DashboardResumeAnalyzer(ResumeAnalyzer):
    def extract_text(self):
        text = super().extract_text()
        if not text.strip():
            raise UnreadableResume("The PDF is unreadable or has no extractable text. Upload a text-based PDF.")
        return text


def selected_job_id(url, *, direct_only=False):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in {"linkedin.com", "www.linkedin.com"}:
        return None
    direct = JOB_PATH.fullmatch(parts.path)
    if not direct and (direct_only or not parts.path.startswith(("/jobs/search/", "/jobs/collections/"))):
        return None
    ids = parse_qs(parts.query, keep_blank_values=True).get("currentJobId", [])
    if direct:
        return direct[1] if not ids or ids == [direct[1]] else None
    return ids[0] if len(ids) == 1 and JOB_ID.fullmatch(ids[0]) else None


def authorized_job(job_id):
    directory = os.environ.get("LINKEDIN_AGENT_AUTHORIZED_JOB_DIR")
    if not directory or not job_id or not JOB_ID.fullmatch(job_id):
        return None
    try:
        with (Path(directory) / f"{job_id}.json").open("rb") as record:
            raw = record.read(128_001)
        if len(raw) > 128_000:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict) or str(data.get("id")) != job_id:
            return None
        url = data.get("url")
        if not isinstance(url, str) or selected_job_id(url, direct_only=True) != job_id:
            return None
        job = {"id": job_id, "url": urlsplit(url)._replace(query="", fragment="").geturl()}
        for key, limit in (("company", 160), ("title", 160), ("location", 160), ("description", 20000)):
            value = data.get(key, "")
            if not isinstance(value, str) or len(value) > limit:
                return None
            job[key] = value.strip() if key == "description" else " ".join(value.split())
        # A locally supplied record may also carry questions the applicant is authorized to use.
        # Never read screening questions from LinkedIn's DOM.
        supplied = data.get("screening_questions")
        if isinstance(supplied,list) and 0 < len(supplied) <= 25:
            from question_analyzer import classify
            try:
                job["screening_questions"] = [classify(item) for item in supplied if isinstance(item,dict)]
            except ValueError:
                pass
        return job
    except (OSError, ValueError):
        return None


def job_skill_match(analyzer, analysis, description):
    match = analyzer.match_job(description, analysis)
    skills = match["matching_skills"]
    return {**match, "unmatched_skills": [skill for skill in analysis["top_skills"] if skill not in skills]}


def reviewed_letter_draft(profile, company, title, description, matching_skills, state=None):
    name = " ".join(f"{profile['first_name']} {profile['last_name']}".split())
    generator = CoverLetterGenerator(name, matching_skills)
    if state and state["consent"]:
        from applicant_context import documents
        from retrieval_engine import retrieve
        evidence = retrieve(description, documents(state["facts"]))
        evidence.extend({"source":"Resume keyword","text":s} for s in matching_skills)
        letter = generator.grounded_draft(company,title,description,evidence,True)
        if letter:
            return letter
    draft = generator.generate(title, company, description)
    opening, start, remainder = draft.partition("\n\nWith my experience in ")
    _, end, closing = remainder.rpartition("\n\nLooking forward to discussing")
    if not start or not end:
        raise ValueError("Unexpected cover letter template.")
    # The template claims experience and past projects the analyzer cannot verify.
    middle = ""
    if matching_skills:
        skills = ", ".join(matching_skills)
        middle = f"\n\nMy resume lists {skills} among the skills mentioned in the posting."
    return (opening + middle + end + closing).strip()
