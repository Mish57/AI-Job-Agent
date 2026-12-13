"""Run the existing agent from a saved dashboard profile in a child process."""
import json
import os
import sys
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from applier import JobApplier
from applicant_context import database, knowledge
from compatibility import assess
from browser_accounts import PRIVATE_HOSTS, DashboardApplier as AccountApplier, connect_account, verify_account
from job_context import (
    MISSING_METADATA, REVIEWED_LETTER_FILE, DashboardResumeAnalyzer, authorized_job,
    job_skill_match, reviewed_letter_draft, selected_job_id,
)
from searcher import JobSearcher
from user_storage import AccountStore, browser_lease, read_json


class TerminalStream:
    """Forward complete terminal lines to the dashboard as log events."""

    def __init__(self, publish):
        self.publish = publish
        self.pending = ""

    def write(self, text):
        lines = (self.pending + text).split("\n")
        self.pending = lines.pop()
        for line in lines:
            self.publish("log", text=line)
        return len(text)

    def flush(self):
        if self.pending:
            self.publish("log", text=self.pending)
            self.pending = ""


def applicant_data(profile):
    user_data = {
        field: profile[field]
        for field in ("first_name", "last_name", "email", "phone", "cover_letter")
    }
    user_data["experience_profile"] = {
        "fresher": profile["experience_level"] == "fresher",
        "total_years": profile["total_years"],
        "domain_years": {row["domain"]: row["years"] for row in profile["domains"]},
    }
    return user_data


class DashboardApplier(AccountApplier):
    """Add job context and a reviewed letter to the existing browser workflow."""

    def __init__(self, session_dir, stop):
        super().__init__(session_dir, stop)
        self._letter_pages = set()

    def begin_job(self, attempt, profile, analyzer, analysis, letter_path, publish):
        self.job_attempt = attempt
        self.job_profile = profile
        self.job_analyzer = analyzer
        self.resume_analysis = analysis
        self.letter_path = letter_path
        self.publish = publish
        self.job = None
        self.has_draft = False
        self.jobs_page = None
        self.letter_monitor = None
        self.letter_target = None
        self.letter_resolved = False

    def _job_event(self, kind, **details):
        self.publish(kind, attempt_id=self.job_attempt, **details)

    def _wait_for_apply_dialog(self, jobs_page, popups):
        modal = super()._wait_for_apply_dialog(jobs_page, popups)
        if modal is not None:
            if self.standard_browser:
                origin = urlsplit(modal.page.url)
                if origin.scheme != "https" or origin.netloc not in PRIVATE_HOSTS:
                    print("External application requires manual handling in your browser.")
                    return None
            try:
                self._publish_job_context(jobs_page, modal)
            except Exception:
                self._job_event("job_context", message=MISSING_METADATA)
                print("  Current job analysis: could not read authorized details. Continuing in your browser.")
        return modal

    def _publish_job_context(self, jobs_page, modal):
        job_id = selected_job_id(jobs_page.url)
        popup_id = selected_job_id(modal.page.url) if modal.page != jobs_page else job_id
        if popup_id != job_id:
            job_id = None
        self.job = authorized_job(job_id)
        if self.job:
            dialog = modal.element_handle(timeout=1000)
            dialog_id = dialog.get_attribute("data-job-id")
            if dialog_id is not None and dialog_id != job_id:
                self.job = None
                job_id = None
            elif self.job["company"]:
                companies = self._dialog_companies(dialog)
                if companies and companies != {self.job["company"].casefold()}:
                    self.job = None
        if not self.job:
            self._job_event("job_context", job={"id": job_id} if job_id else None, message=MISSING_METADATA)
            print("  Current job analysis: no authorized record for the selected job.")
            return

        self.jobs_page = jobs_page
        job = self.job
        description = job["description"]
        match = None
        draft = None
        assessment = None
        state = {"facts":{}, "consent":False}
        match_note = ""
        letter_note = "A draft requires a verified company, job title and description."
        if not description:
            match_note = "The authorized record has no job description."
        elif self.resume_analysis is None:
            match_note = "The resume could not be analyzed for keyword overlap."
            letter_note = "A job-specific draft is unavailable because resume analysis failed."
        else:
            try:
                match = job_skill_match(self.job_analyzer, self.resume_analysis, description)
                with database(self.letter_path.parent.parent) as db:
                    state = knowledge(db)
                assessment = assess(description,self.resume_analysis["top_skills"],state["facts"],self.job_profile,
                                    job["location"],state["consent"])
            except Exception:
                match_note = "Keyword matching failed for this job."
                letter_note = "A job-specific draft is unavailable because keyword matching failed."
            if match is not None and job["company"] and job["title"]:
                try:
                    draft = reviewed_letter_draft(self.job_profile, job["company"], job["title"],
                                                  description, match["matching_skills"],state)
                    letter_note = "Transfer becomes available when the browser pauses at a verified cover letter field."
                except Exception:
                    letter_note = "A job-specific cover letter could not be generated."
        self.has_draft = bool(draft)
        self._job_event("job_context", job=job, match=match, draft=draft, assessment=assessment,
                        match_note=match_note, letter_note=letter_note)
        print(f"  Current job analysis: authorized record matched to job {job_id}.")

    def _fill_all_fields(self, modal, user_data):
        # A permanent profile letter must never substitute for a job-specific draft.
        return super()._fill_all_fields(modal, {**(user_data or {}), "cover_letter": ""})

    @staticmethod
    def _dialog_companies(dialog):
        labels = dialog.evaluate("""dialog => [
            dialog.getAttribute('aria-label') || '',
            ...Array.from(dialog.querySelectorAll('h1,h2,h3,[role="heading"]'))
                .filter(heading => heading.getClientRects().length).map(heading => heading.innerText)
        ]""")
        normalized = [" ".join(label.split()).casefold() for label in labels]
        return {label.removeprefix("apply to ") for label in normalized if label.startswith("apply to ")}

    def _matches_letter_job(self, dialog, page):
        if self.jobs_page.is_closed() or selected_job_id(self.jobs_page.url) != self.job["id"]:
            return False
        job_id = self.job["id"]
        if page != self.jobs_page and selected_job_id(page.url, direct_only=True) != job_id:
            return False
        dialog_id = dialog.get_attribute("data-job-id")
        if dialog_id != job_id and (dialog_id is not None or selected_job_id(page.url, direct_only=True) != job_id):
            return False
        return self._dialog_companies(dialog) == {self.job["company"].casefold()}

    def _review_letter_step(self, source):
        if self.letter_monitor is None or self.letter_resolved or self.stop.is_set():
            return
        page, dialog, modal = self.letter_monitor
        if source["page"] != page or source["frame"] != page.main_frame:
            return
        if self.letter_target is None:
            try:
                fields = self._cover_letter_field(modal).filter(visible=True)
                if fields.count() == 1 and fields.first.is_editable(timeout=500):
                    field = fields.first.element_handle(timeout=500)
                    if (not field.input_value().strip() and dialog.evaluate("(dialog, field) => dialog.contains(field)", field)
                            and self._matches_letter_job(dialog, page)):
                        self.letter_target = field
                        self._job_event("job_letter", state="ready",
                                        message="Review the draft before transferring it to the open application.")
            except (PlaywrightError, ValueError):
                pass
            return
        try:
            approval = read_json(self.letter_path)
            if approval.get("attempt_id") != self.job_attempt or approval.get("job_id") != self.job["id"]:
                return
        except (OSError, ValueError, AttributeError):
            return
        field = self.letter_target
        self.letter_resolved = True
        state = "unavailable"
        message = "The verified application or its empty cover letter field changed. Review it in your browser."
        try:
            letter = approval.get("letter")
            if (isinstance(letter, str) and 0 < len(letter.strip()) <= 12000
                    and dialog.is_visible() and self._matches_letter_job(dialog, page)
                    and dialog.evaluate("(dialog, field) => dialog.contains(field)", field)
                    and not self.stop.is_set()
                    and self._fill_empty_field(field, letter)):
                state = "filled"
                message = "Reviewed cover letter filled. Continue reviewing the application in your browser."
        except (PlaywrightError, ValueError):
            pass
        self._job_event("job_letter", state=state, message=message)
        print(f"  Current job cover letter: {message}")

    def _wait_for_manual_review(self, modal, confirmation):
        self._job_event("screening_review", questions=(self.job or {}).get("screening_questions", []))
        print("Screening assistant available on the dashboard for questions requiring applicant input.")
        if not self.has_draft or self.stop.is_set():
            return super()._wait_for_manual_review(modal, confirmation)

        page = modal.page
        timer = None
        try:
            dialog = modal.element_handle(timeout=1000)
            if page not in self._letter_pages:
                page.expose_binding("__jobAgentTransferLetter", self._review_letter_step)
                self._letter_pages.add(page)
            self.letter_monitor = page, dialog, modal
            self._job_event("job_letter", state="waiting",
                            message="Waiting for an empty cover letter field that can be verified for this job.")
            timer = page.evaluate("""() => {
                let pending = false;
                return setInterval(async () => {
                    if (pending) return;
                    pending = true;
                    try { await window.__jobAgentTransferLetter(); }
                    catch { /* The local worker or the tracked dialog may have closed. */ }
                    finally { pending = false; }
                }, 450);
            }""")
        except (PlaywrightError, ValueError):
            self.letter_monitor = None
            self._job_event("job_letter", state="unavailable", message="The cover letter field is unavailable in your browser.")
        try:
            return super()._wait_for_manual_review(modal, confirmation)
        finally:
            self.letter_monitor = None
            if timer is not None and not page.is_closed():
                try:
                    page.evaluate("(timer) => clearInterval(timer)", timer)
                except PlaywrightError:
                    pass


def run_agent(profile, resume_path, stop, publish, browser_profile, identity, *, standard_browser=False):
    user_data = applicant_data(profile)
    applier = DashboardApplier(session_dir=browser_profile, stop=stop)
    applier.standard_browser = standard_browser
    applier.verified_browser = True
    try:
        applier._validate_resume(resume_path, user_data)
        if stop.is_set():
            return
        if not verify_account(applier, stop, identity):
            if stop.is_set():
                return
            publish("linkedin_invalid")
            raise ValueError("LinkedIn login could not be verified. Connect your account again.")
        print("🔍 Analyzing your resume...")
        analyzer = None
        try:
            analyzer = DashboardResumeAnalyzer(resume_path)
            analysis = analyzer.analyze()
            print(f"✅ Found skills: {', '.join(analysis['top_skills'])}")
        except Exception:
            analysis = None
            print("⚠️ Resume keyword analysis failed. Applications can still continue.")
        print("🏹 Opening Hunting Grounds...")
        jobs = JobSearcher().search_jobs(profile["role"], profile["location"])

        applied_count = 0
        for job in jobs:
            if stop.is_set():
                break
            attempt = uuid.uuid4().hex
            applier.begin_job(attempt, profile, analyzer, analysis, Path(resume_path).parent / REVIEWED_LETTER_FILE, publish)
            publish("attempt_started", attempt_id=attempt)
            print(f"\n⚡ AUTONOMOUS ATTEMPT: {job['title']}")
            try:
                submitted = bool(applier.apply_to_job(job["url"], resume_path, user_data=user_data))
            except Exception as error:
                print(f"❌ Critical loop error: {error}. Moving to next.")
                publish("attempt_finished", attempt_id=attempt, submitted=False, error=True)
                continue
            publish("attempt_finished", attempt_id=attempt, submitted=submitted)
            if submitted:
                applied_count += 1
                print(f"📈 Total Applied so far: {applied_count}")
            print("😴 Resting for 5 seconds...")
            if stop.wait(5):
                break
            if applied_count >= 20:
                print("🏆 Daily Goal Reached! Stopping.")
                break
    finally:
        applier.stop_session()


def run_connection(browser_profile, generation, stop, publish, *, standard_browser=False):
    applier = JobApplier(use_tor=False, session_dir=browser_profile)
    applier.standard_browser = standard_browser
    try:
        account = connect_account(applier, stop)
        if account and not stop.is_set():
            print("Closing the verified browser session to save it for future agent runs.")
    finally:
        applier.stop_session()
    if stop.is_set():
        return
    if not account:
        raise ValueError("LinkedIn login was not verified. Retry and open LinkedIn Home after signing in.")
    publish("linkedin_verified", generation=generation, **account)
    print("LinkedIn account verified. Confirm your saved applicant information on the dashboard.")


def main():
    wire = sys.stdout

    def publish(kind, **details):
        print(json.dumps({"kind": kind, **details}, ensure_ascii=False), file=wire, flush=True)

    request = json.loads(sys.stdin.readline())
    browser_options = {"standard_browser": True} if sys.argv[1:] == ["--desktop"] else {}
    stop = Event()
    terminal = TerminalStream(publish)

    def listen_for_stop():
        os.read(sys.stdin.fileno(), 1)  # The dashboard closes the pipe to request a stop.
        stop.set()

    Thread(target=listen_for_stop, daemon=True).start()
    with redirect_stdout(terminal), redirect_stderr(terminal):
        try:
            accounts = AccountStore(Path(request["user_directory"]))
            with browser_lease(accounts.lease_path):
                generation = request["generation"]
                account = accounts.current()
                if account.get("generation") != generation:
                    raise ValueError("The selected LinkedIn profile changed before the worker started.")
                browser_profile = accounts.profile_path(generation)
                if request["mode"] == "connect":
                    if account.get("identity"):
                        raise ValueError("This LinkedIn profile is already connected.")
                    run_connection(browser_profile, generation, stop, publish, **browser_options)
                else:
                    if request["mode"] != "agent" or not account.get("identity"):
                        raise ValueError("Connect a LinkedIn account before starting the agent.")
                    run_agent(request["profile"], request["resume_path"], stop, publish, browser_profile,
                              account["identity"], **browser_options)
        except Exception as error:
            print(f"❌ Agent error: {error}")
            return 1
        finally:
            terminal.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
