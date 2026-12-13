from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright
from playwright_stealth import Stealth
from PyPDF2 import PdfReader
from io import BytesIO
from pathlib import Path
import time
import os
import socket
import re
import unicodedata
from urllib.parse import urlsplit

from browser_selection import companion_root, launch_browser

APPLY_DIALOGS = (
    "dialog[open], [role='dialog'], [aria-modal='true'], "
    ".jobs-easy-apply-modal, .jobs-easy-apply-content, [data-test-modal], .artdeco-modal__content, "
    "[data-testid*='easy-apply' i], [data-view-name*='easy-apply' i]"
)
APPLY_STEP_BUTTON = re.compile(
    r"^(?:Next|Continue to next step|Review(?: your application)?|Submit application)$", re.I
)
RESUME_LABEL = re.compile(r"\b(?:r[ée]sum[ée]|cv)\b", re.I)
MAX_RESUME_BYTES = 2_000_000
EXPERIENCE_QUESTION = re.compile(r"\bexperience\b", re.I)
EXPERIENCE_YEARS_LABEL = re.compile(
    r"(?:(?:how many |(?:no\.?|number) of )?(?:total )?years? (?:of )?|total )"
    r"(?P<before>.*?)\bexperience\b(?P<after>.*)"
)
PROFESSIONAL_SCOPE = {"professional", "work", "employment", "industry"}
DOMAIN_SEPARATOR = re.compile(r",\s*(?:and\s+)?|\s+(?:and|&|\+)\s+")
NON_PROFESSIONAL_SCOPE = re.compile(
    r"\b(?:academic|personal|volunteer|unpaid|university|school) (?:work|experience|projects?)\b"
    r"|\b(?:coursework|internships?|non[- ]professional|non[- ]work)\b"
)

# Enter verified professional experience only. Set fresher to True only if there is none.
VERIFIED_EXPERIENCE_PROFILE = {
    "fresher": True,
    "total_years": None,
    "domain_years": {"Information Technology": 0, "Engineering": 0},
    "aliases": {},  # Alternate domain label -> configured domain label.
    "combined_years": {},  # Tuple of domains -> verified years for those domains together.
}


class JobApplier:
    def __init__(self, use_tor=False, session_dir=None):
        self.use_tor = use_tor
        self.standard_browser = False
        self.verified_browser = False
        self.session_dir = session_dir
        self.playwright = None
        self.browser_context = None
        self.page = None

    def start_session(self):
        """Starts a persistent browser session and keeps it open."""
        if self.browser_context:
            return

        if not self.playwright:
            self.playwright = sync_playwright().start()
        
        script_dir = os.path.dirname(os.path.abspath(__file__))
        session_dir = self.session_dir or os.path.join(script_dir, "data/browser_session")
        
        browser_args = ["--disable-blink-features=AutomationControlled"]
        if self.use_tor:
            browser_args.append("--proxy-server=socks5://127.0.0.1:9050")

        options = {} if self.standard_browser else dict(
            args=browser_args,
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        if self.standard_browser and os.environ.get("JOB_AGENT_TOR_PRIVACY") == "1":
            # The applicant opts in locally. Do not rotate circuits or fall back to a direct connection.
            try:
                with socket.create_connection(("127.0.0.1", 9050), timeout=3):
                    pass
            except OSError:
                raise RuntimeError("Local Tor SOCKS proxy unavailable on port 9050. Start your local Tor service or restart without --tor.") from None
            options["proxy"] = {"server": "socks5://127.0.0.1:9050"}
            print("Using the requested local SOCKS proxy for this browser; Tor connectivity is not independently verified.", flush=True)
        self.browser_context = launch_browser(
            self.playwright, companion_root() if self.standard_browser else session_dir,
            profile=session_dir, verified=self.verified_browser, **options,
        )
        self.page = next((page for page in self.browser_context.pages if page.url == "about:blank"), None)
        if self.page is None:
            self.page = self.browser_context.new_page()
        if not self.standard_browser:
            Stealth().apply_stealth_sync(self.page)
        
        print("💡 TIP: Agar browser mein login nahi hai, toh abhi login kar lein.")
        print("⏳ 2 seconds wait - Abhi login kar sakte hain...")
        time.sleep(2)

    def _screenshot(self, name):
        """Save a debug screenshot."""
        pass

    def _click_easy_apply(self):
        page = self.page
        buttons = page.get_by_role("button", name=re.compile(r"^Easy Apply(?: to .+)?$", re.I))
        job_actions = page.locator(
            ".jobs-apply-button--top-card, .jobs-s-apply button, button.jobs-apply-button, "
            ".jobs-search__job-details button, .jobs-details button, "
            "[data-testid='job-details'] button, [data-view-name='job-details'] button, "
            "[data-view-name='job-apply-button'], [data-view-name='job-apply-button'] button, "
            "button[aria-label^='Easy Apply to ' i]"
        )
        easy_apply = buttons.and_(job_actions).and_(page.locator(
            ":not([aria-pressed], .search-reusables__filters-bar *, .jobs-search-box__filters *)"
        )).filter(visible=True)
        job_cards = page.locator(
            ".job-card-container, li.jobs-search-results__list-item, [data-occludable-job-id], "
            "[data-view-name='job-card'], [data-view-name='job-search-job-card'], "
            "[data-testid='job-card'], main a[href*='/jobs/view/']"
        ).filter(visible=True)

        try:
            easy_apply.or_(job_cards).first.wait_for(timeout=10000)
        except PlaywrightTimeoutError:
            return False

        # The selected job may already have an Apply button even if the cards don't match.
        try:
            easy_apply.first.click(timeout=3000)
            return True
        except PlaywrightTimeoutError:
            pass

        for idx, card in enumerate(job_cards.all(), start=1):
            try:
                card.click(timeout=3000)
                easy_apply.first.click(timeout=4000)
                return True
            except PlaywrightTimeoutError:
                print(f"  ⏭️ Job card #{idx} has no actionable Easy Apply button. Trying next...")
            except Exception as e:
                print(f"  ⚠️ Failed to click job card #{idx}: {e}")

        return False

    def _wait_for_apply_dialog(self, jobs_page, popups):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            pages = [page for page in [jobs_page, *popups] if not page.is_closed()]
            if not pages:
                break
            for page in pages:
                candidates = page.locator(APPLY_DIALOGS)
                controls = page.get_by_role("button", name=APPLY_STEP_BUTTON).filter(visible=True)
                dialog = candidates.filter(has=controls).first
                try:
                    # The wrapper can have no box (for example, with display: contents).
                    dialog.wait_for(state="attached", timeout=500)
                    return dialog
                except PlaywrightTimeoutError:
                    continue
                except PlaywrightError:
                    if not page.is_closed():
                        raise

        for page in [jobs_page, *popups]:
            kind = "jobs tab" if page is jobs_page else "application popup"
            if page.is_closed():
                print(f"  Easy Apply diagnostics [{kind}] tab closed")
                continue
            url = urlsplit(page.url)
            candidates = page.locator(APPLY_DIALOGS)
            controls = candidates.get_by_role("button", name=APPLY_STEP_BUTTON).filter(visible=True)
            print(f"  Easy Apply diagnostics [{kind}] {url.hostname or url.scheme}{url.path}: "
                  f"{candidates.count()} dialog candidates, {controls.count()} visible form actions")
        print(f"  Easy Apply diagnostics: {len(self.browser_context.pages)} open tabs, "
              f"{len(popups)} popups opened by the jobs tab")
        return None

    def apply_to_job(self, job_url, resume_path, user_data=None):
        """Fill known application fields and leave live submission for manual review."""
        try:
            resume = self._validate_resume(resume_path, user_data or {})
        except (OSError, ValueError) as e:
            print(f"📊 Status: FAILED (Resume validation: {e})")
            return False

        if not self.browser_context:
            self.start_session()

        print(f"🚀 Navigating to: {job_url}")
        try:
            if self.page is None or self.page.is_closed():
                self.page = next((page for page in self.browser_context.pages if page.url == job_url), None)
                if self.page is None:
                    self.page = self.browser_context.new_page()
                    if not self.standard_browser:
                        Stealth().apply_stealth_sync(self.page)
            self.page.goto(job_url, timeout=60000, wait_until="domcontentloaded")
        except Exception as e:
            print(f"📊 Status: FAILED (Navigation Error: {e})")
            return False

        self._screenshot("after_navigate")

        try:
            jobs_page = self.page
            popups = []

            def record_popup(page):
                popups.append(page)

            jobs_page.on("popup", record_popup)
            try:
                if not self._click_easy_apply():
                    self._screenshot("no_easy_apply_found")
                    print("📊 Status: SKIPPED (No valid Easy Apply button found on this page)")
                    return False
                modal = self._wait_for_apply_dialog(jobs_page, popups)
            finally:
                jobs_page.remove_listener("popup", record_popup)

            if modal is None:
                self._screenshot("modal_not_found")
                print("📊 Status: FAILED (No Easy Apply dialog with visible form actions detected)")
                return False

            self.page = modal.page
            print(f"  Easy Apply dialog detected in the {'jobs tab' if self.page is jobs_page else 'application popup'}.")
            local_fixture = urlsplit(job_url).scheme == "file"
            submit = modal.get_by_role("button", name="Submit application", exact=True).filter(visible=True).first
            review = modal.get_by_role("button", name=re.compile(r"^Review(?: your application)?$", re.I)).filter(visible=True).first
            next_step = modal.get_by_role("button", name=re.compile(r"^(?:Next|Continue to next step)$", re.I)).filter(visible=True).first
            navigation = submit.or_(review).or_(next_step).first
            confirmation = self.page.get_by_text(
                re.compile(r"\bapplication (?:was |has been )?(?:sent|submitted|received)\b", re.I)
            ).filter(visible=True).first

            # --- Navigate through form steps ---
            resume_confirmed = False
            for step in range(15):
                time.sleep(0.5)
                print(f"  📝 Form step {step + 1}...")
                self._screenshot(f"form_step_{step + 1}")

                navigation.wait_for(timeout=5000)
                unresolved_experience = self._fill_all_fields(modal, user_data)

                local_page = local_fixture and urlsplit(self.page.url).scheme == "file"
                try:
                    if not resume_confirmed:
                        resume_confirmed = self._upload_resume(modal, resume)
                except (PlaywrightError, ValueError) as e:
                    print(f"  ⚠️ Resume upload: {e}")
                    if not local_page:
                        return self._wait_for_manual_review(modal, confirmation)
                    return False

                if unresolved_experience or (not local_page and self._has_unanswered_fields(modal)):
                    return self._wait_for_manual_review(modal, confirmation)

                # Only file-based test fixtures can exercise the automated final click.
                if submit.is_visible():
                    if not local_page:
                        return self._wait_for_manual_review(modal, confirmation)
                    submit.click(timeout=5000)
                    try:
                        submit.wait_for(state="hidden", timeout=8000)
                        confirmation.wait_for(timeout=8000)
                    except PlaywrightTimeoutError:
                        print("📊 Status: FAILED (Application submission was not confirmed)")
                        return False
                    print("📊 Status: APPLIED ✅")
                    self._screenshot("applied_success")
                    # Close the success popup
                    self._click_if_visible([
                        "button:has-text('Done')",
                        "button[aria-label='Dismiss']",
                        "button.artdeco-modal__dismiss",
                    ])
                    return True

                # 2. Review (second to last step)
                elif review.is_visible():
                    review.click(timeout=5000)
                    print("  ➡️ Clicked Review")
                    continue

                # 3. Next
                elif next_step.is_visible():
                    next_step.click(timeout=5000)
                    print("  ➡️ Clicked Next")
                    continue

                else:
                    # Log what buttons ARE visible for debugging
                    all_buttons = self.page.query_selector_all("button")
                    visible_buttons = []
                    for btn in all_buttons:
                        try:
                            if btn.is_visible():
                                txt = btn.inner_text().strip()
                                if txt:
                                    visible_buttons.append(txt)
                        except:
                            pass
                    print(f"  ⚠️ Visible buttons: {visible_buttons}")
                    print("  ⚠️ No navigation button found. Stopping.")
                    break

            print("📊 Status: FAILED (Could not complete all form steps)")
            return False

        except Exception as e:
            print(f"📊 Status: FAILED ({e})")
            self._screenshot("exception_error")
            return False

    def _has_unanswered_fields(self, modal):
        fields = modal.locator("input:enabled, textarea:enabled, select:enabled").filter(visible=True)
        return fields.evaluate_all("""fields => fields.some(field => {
            if (field.readOnly || ['button', 'submit', 'reset', 'file', 'hidden'].includes(field.type))
                return false;
            if (field.type === 'radio')
                return !fields.some(other => other.type === 'radio' && other.name === field.name && other.checked);
            if (field.type === 'checkbox')
                return (field.required || field.getAttribute('aria-required') === 'true') && !field.checked;
            return !field.value.trim();
        })""")

    def _wait_for_manual_review(self, modal, confirmation):
        print("📊 Status: REVIEW REQUIRED (Review answers and submit or close the dialog in your browser)", flush=True)
        page = modal.page
        try:
            # Keep the browser open while the user moves between application steps.
            page.wait_for_function("""dialog => {
                if (!dialog.isConnected || dialog.matches('dialog:not([open])')) return true;
                for (let element = dialog; element; element = element.parentElement) {
                    const style = getComputedStyle(element);
                    if (style.display === 'none' || style.visibility === 'hidden') return true;
                }
                return false;
            }""", arg=modal.element_handle(timeout=2000), timeout=0)
            confirmation.wait_for(timeout=3000)
        except PlaywrightTimeoutError:
            return False
        except PlaywrightError:
            if page.is_closed():
                return False
            raise
        print("📊 Status: APPLIED ✅ (confirmed after manual submission)")
        return True

    def _click_if_visible(self, selectors):
        """Try a list of selectors and click the first visible one."""
        for sel in selectors:
            try:
                button = self.page.locator(sel).filter(visible=True).first
                if button.is_visible():
                    button.click(timeout=2000)
                    return True
            except Exception:
                pass
        return False

    @staticmethod
    def _cover_letter_field(form):
        return form.locator("textarea").and_(form.get_by_label(re.compile(r"\bcover letter\b", re.I)))

    @staticmethod
    def _fill_empty_field(field, value):
        if value and value.strip() and field.is_visible() and not field.input_value().strip():
            field.fill(value, timeout=2000)
            return True
        return False

    def _fill_all_fields(self, form, user_data):
        """Fill known fields with user-supplied values."""
        user_data = user_data or {}
        name_parts = user_data.get("name", "").split()
        first_name = user_data.get("first_name", "")
        last_name = user_data.get("last_name", "")
        if len(name_parts) == 2:
            first_name = first_name or name_parts[0]
            last_name = last_name or name_parts[1]

        fields = [
            (form.locator("input[id*='phoneNumber'], input[type='tel'], input[name*='phone']"), user_data.get("phone")),
            (form.locator("input[id*='firstName'], input[name*='firstName']"), first_name),
            (form.locator("input[id*='lastName'], input[name*='lastName']"), last_name),
            (form.locator("input[id*='email'], input[type='email'], input[name*='email']"), user_data.get("email")),
            (self._cover_letter_field(form), user_data.get("cover_letter")),
        ]
        for fields_of_type, value in fields:
            field = fields_of_type.filter(visible=True).first
            try:
                self._fill_empty_field(field, value)
            except Exception as e:
                print(f"  ⚠️ Field fill error: {e}")

        profile = user_data.get("experience_profile", VERIFIED_EXPERIENCE_PROFILE)
        return self._fill_experience_fields(form, profile if isinstance(profile, dict) else {})

    @staticmethod
    def _experience_answer(question, profile):
        """Resolve years and describe the basis for the decision for terminal logs."""
        def normalize(text):
            return " ".join(unicodedata.normalize("NFKC", text).casefold().split())

        def verified_years(value):
            years = str(value).strip()
            return years if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", years) else None

        def entries(key):
            values = profile.get(key)
            return values.items() if isinstance(values, dict) else ()

        label = normalize(question).rstrip(" .?:")
        label, years_suffix = re.subn(r"\s*\((?:in )?years?\)$", "", label)
        match = EXPERIENCE_YEARS_LABEL.fullmatch(label)
        if not match and years_suffix:
            match = EXPERIENCE_YEARS_LABEL.fullmatch(f"years of {label}")
        if not match or NON_PROFESSIONAL_SCOPE.search(label):
            return None, "wording does not establish the requested professional experience in years"

        before = match["before"].split()
        scope = set()
        while before and before[-1] in PROFESSIONAL_SCOPE | {"total", "relevant"}:
            scope.add(before.pop())
        prompt = r"(?:do you (?:currently )?have|have you (?:had|gained))"
        after = re.sub(rf"(?:^| ){prompt}$", "", match["after"].strip())
        after = re.sub(rf"^{prompt}\b", "", after).strip()
        domain_intro = re.fullmatch(r"(?:(?:working )?(?:with|in|as|on|using|of) |[:–—-] )(.+)", after)
        if after and (not domain_intro or before):
            return None, "could not isolate the requested domain and scope"
        domain = domain_intro[1] if domain_intro else " ".join(before)
        domain = re.sub(r"^(?:the field of |the area of )", "", domain)
        if re.match(r"(?:working )?as ", after):
            domain = re.sub(r"^(?:a|an) ", "", domain)
        if re.search(r"[?;:]|\b(?:do|did|can|could|would|are|have) you\b", domain):
            return None, "could not isolate one experience question"

        domains = {
            normalize(name): verified_years(value)
            for name, value in entries("domain_years") if isinstance(name, str)
        }
        aliases = {
            normalize(name): normalize(target)
            for name, target in entries("aliases") if isinstance(name, str) and isinstance(target, str)
        }
        combined = entries("combined_years")
        total = verified_years(profile.get("total_years"))
        fresher = profile.get("fresher") is True
        if fresher:
            configured = [total, *domains.values(), *(verified_years(value) for _, value in combined)]
            if any(re.search(r"[1-9]", years) for years in configured if years is not None):
                return None, "the fresher flag conflicts with configured positive years"

        if not domain:
            if fresher:
                return "0", "total professional experience (verified fresher profile)"
            if "relevant" in scope:
                return None, "the form does not specify what experience is relevant"
            return total, "total professional experience" if total is not None else "no verified total years configured"

        canonical = aliases.get(domain, domain)
        if domains.get(canonical) is not None:
            return domains[canonical], f"verified domain: {canonical}"
        if re.search(r"\bor\b|\s/\s", domain):
            return None, f"ambiguous alternatives: {domain}"

        parts = [part.strip() for part in DOMAIN_SEPARATOR.split(domain)]
        skills = frozenset(aliases.get(part, part) for part in parts)
        if "" in skills:
            return None, f"incomplete domain list: {domain}"
        if len(parts) > 1:
            for names, value in combined:
                if not isinstance(names, tuple) or not all(isinstance(name, str) for name in names):
                    continue
                if frozenset(normalize(name) for name in names) == skills:
                    years = verified_years(value)
                    if years is not None:
                        return years, f"verified combined domains: {', '.join(sorted(skills))}"
            if all(domains.get(skill) is not None and not domains[skill].strip("0.") for skill in skills):
                return "0", f"verified zero for each domain: {', '.join(sorted(skills))}"

        if fresher and scope & PROFESSIONAL_SCOPE:
            return "0", f"{domain} (verified fresher profile)"
        if len(parts) > 1:
            return None, f"no verified combined years for {', '.join(sorted(skills))}"
        return None, f"no verified years for domain: {canonical}"

    def _fill_experience_fields(self, form, profile):
        def question_text(label):
            label = " ".join(label.split()).strip(" *")
            # Some labels repeat the question for screen readers.
            return re.sub(r"^(.+?)(?:\s*\*\s*|\s+|(?<=\?))\1$", r"\1", label, flags=re.I)

        # Playwright visibility includes rendered controls below the dialog's scroll area.
        experience_inputs = form.locator(
            "input:is(:not([type]), [type='text' i], [type='number' i]):enabled:not([readonly])"
        ).filter(visible=True)
        unresolved = False
        for field in experience_inputs.all():
            question = None
            try:
                labels = field.evaluate(r"""input => {
                    const visibleText = label => label?.getClientRects().length &&
                        getComputedStyle(label).visibility === 'visible' ? label.innerText : '';
                    const references = (input.getAttribute('aria-labelledby') || '').split(/\s+/);
                    const ariaLabel = references.map(id => visibleText(input.ownerDocument.getElementById(id))).join(' ');
                    return [...Array.from(input.labels, visibleText), ariaLabel, input.getAttribute('aria-label') || ''];
                }""", timeout=2000)
                labels = [question_text(label) for label in labels]
                question = next((label for label in labels if EXPERIENCE_QUESTION.search(label)), None)
                if question is None:
                    continue
                print(f"  Experience question detected: {question}")
                if field.input_value(timeout=2000).strip():
                    print("  Experience question already answered; preserving the existing value.")
                    continue

                years, reason = self._experience_answer(question, profile)
                if years is None:
                    print(f"  Unresolved experience question: {question} ({reason}).")
                    unresolved = True
                    continue
                print(f"  Experience match: {reason}")
                if not field.evaluate("""(input, years) => {
                    const probe = input.cloneNode();
                    probe.value = years;
                    return !input.value.trim() && !input.validity.badInput &&
                        probe.value === years && probe.validity.valid;
                }""", years, timeout=2000):
                    print(f"  Unresolved experience question: {question} (field rejected {years} or already has input).")
                    unresolved = True
                    continue
                field.fill(years, timeout=2000)
                answer = field.input_value(timeout=2000).strip()
                if answer == years:
                    print(f"  Answered experience question: {question} = {answer}")
                else:
                    print(f"  Unresolved experience question: {question} (field did not retain {years}).")
                    unresolved = True
            except PlaywrightError as e:
                print(f"  Experience field fill error{f' for {question}' if question else ''}: {e}")
                unresolved = unresolved or question is not None
        return unresolved

    @staticmethod
    def _validate_resume(resume_path, user_data):
        path = Path(resume_path).expanduser()
        if not path.is_file():
            raise ValueError(f"Resume file does not exist: {path}")
        if path.suffix.lower() != ".pdf":
            raise ValueError(f"{path.name} must be a PDF file.")
        with path.open("rb") as file:
            content = file.read(MAX_RESUME_BYTES)
        if len(content) >= MAX_RESUME_BYTES:
            raise ValueError(f"{path.name} must be smaller than 2 MB.")
        if not content.startswith(b"%PDF-"):
            raise ValueError(f"{path.name} is not a valid PDF file.")
        try:
            reader = PdfReader(BytesIO(content))
            first_page = reader.pages[0].extract_text() or ""
        except Exception as e:
            raise ValueError(f"Could not read the first page of {path.name}. Use a readable PDF.") from e

        def normalize_name(text):
            return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))

        first = user_data.get("first_name", "").strip()
        last = user_data.get("last_name", "").strip()
        name = normalize_name(f"{first} {last}" if first and last else user_data.get("name", ""))
        if not name or f" {name} " not in f" {normalize_name(first_page)} ":
            raise ValueError(f"Could not match the configured applicant name on the first page of {path.name}.")
        return {"name": path.name, "mimeType": "application/pdf", "buffer": content}

    def _upload_resume(self, form, resume):
        name = resume["name"]
        chooser_button = form.get_by_role(
            "button", name=re.compile(r"^(?:Upload|Attach|Replace) (?:a |your )?(?:r[ée]sum[ée]|cv)\b", re.I)
        ).filter(visible=True).first
        required = form.get_by_text(re.compile(r"\b(?:a )?r[ée]sum[ée] is required\b", re.I)).filter(visible=True).first
        heading = form.get_by_text(
            re.compile(r"^(?:r[ée]sum[ée]|cv)(?:\s*(?:\((?:optional|required)\)|\*))?$", re.I)
        ).filter(visible=True).first
        inputs = form.locator("input[type='file']:enabled:not([hidden] *, [aria-hidden='true'] *)")
        named_inputs = inputs.and_(form.get_by_label(RESUME_LABEL).or_(
            form.locator("input[id*='resume' i], input[name*='resume' i]")
        ))
        if not (chooser_button.is_visible() or required.is_visible() or named_inputs.count()):
            if not heading.is_visible():
                return False
            if not inputs.count() and form.get_by_role("button", name="Submit application", exact=True).first.is_visible():
                return False  # The final review may only show a resume summary.

        try:
            inputs.or_(chooser_button).first.wait_for(state="attached", timeout=5000)
            if named_inputs.count() == 1:
                named_inputs.set_input_files(resume, timeout=5000)
            elif chooser_button.is_visible():
                with form.page.expect_file_chooser(timeout=5000) as chooser:
                    chooser_button.click(timeout=5000)
                chooser.value.set_files(resume, timeout=5000)
            else:
                if inputs.count() != 1:
                    raise ValueError("Could not identify a single resume file input on this step.")
                inputs.set_input_files(resume, timeout=5000)
        except PlaywrightError as e:
            raise ValueError(f"Could not attach {name} to the resume control: {str(e).splitlines()[0]}") from e

        attached = form.get_by_text(name, exact=True).or_(form.get_by_title(name, exact=True)).filter(visible=True).first
        rejected = form.get_by_text(re.compile(
            r"(?:r[ée]sum[ée] upload failed|failed to upload|unable to upload|file type.*not supported|file.*too large)", re.I
        )).filter(visible=True).first
        uploading = form.get_by_text(re.compile(r"^Uploading(?: (?:a |your )?r[ée]sum[ée])?[.\u2026]*$", re.I)).filter(visible=True).first
        try:
            attached.or_(rejected).first.wait_for(timeout=10000)
            uploading.wait_for(state="hidden", timeout=10000)
            if rejected.is_visible():
                raise ValueError(f"The form rejected {name}: {rejected.inner_text(timeout=2000)}")
            option = form.get_by_role(
                "radio", name=re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", re.I)
            ).filter(visible=True).first
            if option.is_visible() and not option.is_checked():
                option.check(timeout=5000)
            required.wait_for(state="hidden", timeout=5000)
        except PlaywrightTimeoutError as e:
            raise ValueError(f"The form did not confirm {name} or still reports that a resume is required.") from e
        print(f"  ✅ Resume confirmed in the application: {name}")
        return True

    def stop_session(self):
        try:
            if self.browser_context:
                self.browser_context.close()
        except:
            pass
        try:
            if self.playwright:
                self.playwright.stop()
        except:
            pass
