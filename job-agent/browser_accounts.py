"""Verify the signed-in account through LinkedIn's own Chromium interface."""
import json
import re
import time
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from applier import JobApplier

LOGIN_URL = "https://www.linkedin.com/login"
FEED_URL = "https://www.linkedin.com/feed/"
LOGIN_TIMEOUT_SECONDS = 180
NAVIGATION = "#global-nav, .global-nav, [data-view-name='global-nav'], header nav, header [role='navigation']"
ME_MENU = (
    ".global-nav__me, .global-nav__me-menu, [data-view-name='global-nav-me'], "
    "[data-view-name='global-nav-me-menu'], [data-testid='account-menu']"
)
ME_TRIGGER = (
    ".global-nav__primary-link-me-menu-trigger, "
    "[data-view-name='global-nav-me']:is(button, [role='button'])"
)
PROFILE_NAME = (
    ".artdeco-entity-lockup__title, .global-nav__me-name, [data-testid='account-name'], "
    ".profile-card-name, [data-anonymize='person-name']"
)
SELF_CARD = "main .feed-identity-module, aside .feed-identity-module, [data-view-name='identity-module'], [data-view-name='feed-identity-module']"
PRIVATE_HOSTS = {"www.linkedin.com", "linkedin.com"}


class DashboardApplier(JobApplier):
    def __init__(self, session_dir, stop):
        super().__init__(use_tor=False, session_dir=session_dir)
        self.stop = stop
        self.review_pages = set()

    def _close_review_on_stop(self, source):
        page = source["page"]
        if self.stop.is_set() and source["frame"] == page.main_frame and not page.is_closed():
            page.close()

    def _wait_for_manual_review(self, modal, confirmation):
        # Keep the original review and submission detection path. Pump a cancellation
        # callback on Playwright's own thread so stopping can close Chromium cleanly.
        if self.stop.is_set():
            return False
        page = modal.page
        timer = None
        try:
            if page not in self.review_pages:
                page.expose_binding("__jobAgentCloseOnStop", self._close_review_on_stop)
                self.review_pages.add(page)
            timer = page.evaluate("""() => setInterval(
                () => window.__jobAgentCloseOnStop().catch(() => {}), 350
            )""")
        except PlaywrightError:
            pass  # The dashboard can still stop the worker if the page has navigated.
        try:
            return super()._wait_for_manual_review(modal, confirmation)
        finally:
            if timer is not None and not page.is_closed():
                try:
                    page.evaluate("(timer) => clearInterval(timer)", timer)
                except PlaywrightError:
                    pass


def member_identity(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc not in PRIVATE_HOSTS:
        return None
    match = re.fullmatch(r"/in/([a-z0-9_%.-]+)/?", parts.path, re.I)
    return match[1].casefold() if match else None


def _network_failure(error):
    """Classify the navigation failure without showing URLs, headers or form data."""
    message = str(error)
    if any(code in message for code in ("ERR_SOCKS", "ERR_PROXY", "ERR_TUNNEL")):
        return "Proxy connection failed. Check the selected network in Network and Privacy Settings."
    if "ERR_NAME_NOT_RESOLVED" in message or "ERR_DNS" in message:
        return "DNS lookup failed for LinkedIn. Check your network and DNS settings."
    if "ERR_CERT" in message or "ERR_SSL" in message:
        return "TLS certificate or secure connection failed. Check your clock and network. Keep certificate checks enabled."
    if isinstance(error, PlaywrightTimeout) or "TIMED_OUT" in message:
        return "LinkedIn page load timed out. Check your connection and try again later."
    if "ERR_INTERNET_DISCONNECTED" in message:
        return "The browser is offline. Reconnect to the network before signing in."
    if "ERR_BLOCKED" in message:
        return "Browser or network policy blocked navigation. Check with your administrator."
    if "ERR_CONNECTION" in message or "ERR_NETWORK" in message:
        return "The network connection to LinkedIn failed or was interrupted before verification."
    if "has been closed" in message:
        return "The browser closed before LinkedIn verification finished."
    return "The browser could not finish loading LinkedIn. Check the browser window and your connection."


def _response_failure(status):
    if status == 401:
        return "LinkedIn requires authentication. Sign in manually using the LinkedIn account controls."
    if status == 407:
        return "The network proxy requires authentication. Check your network configuration."
    if status == 429:
        return "LinkedIn rate limit reached. Stop and wait for LinkedIn to permit another attempt."
    if status in (403, 451, 999):
        return "Access denied. Check LinkedIn's instructions or contact support. Do not retry around this restriction."
    if status >= 500:
        return "LinkedIn or an upstream service is unavailable. Try again later."
    if status >= 400:
        return "LinkedIn did not accept the page request. Check the browser for instructions."
    return None


def _account_evidence(page, open_menu):
    page_url = page.url
    parts = urlsplit(page_url)
    if parts.scheme != "https" or parts.netloc not in PRIVATE_HOSTS:
        return None, "Waiting for the browser to reach LinkedIn."
    path = parts.path.rstrip("/")
    if re.match(r"^/(?:checkpoint|challenge)(?:/|$)", path):
        return None, "LinkedIn security check in progress. Complete it manually in the browser."
    if re.match(r"^/(?:login|uas|authwall|start)(?:/|$)", path):
        if page.locator("#error-for-username, #error-for-password, #login-error, input[aria-invalid=true]").filter(visible=True).count():
            return None, "LinkedIn reported a sign-in problem. Review the form and follow LinkedIn's instructions."
        return None, "LinkedIn sign-in page reached. Complete manual sign-in in the browser."
    if page.locator("input[type='password']").filter(visible=True).count():
        return None, "A sign-in form is still visible."

    nav = page.locator(NAVIGATION)
    trigger = nav.locator(ME_TRIGGER).filter(visible=True)
    if not trigger.count():
        trigger = nav.get_by_role("button", name=re.compile(
            r"^(?:Me(?:\s+.+)?|(?:my )?profile(?: menu)?|account menu)$", re.I,
        )).filter(visible=True)
    if not trigger.count():
        return None, "LinkedIn loaded. Waiting for the signed-in account menu."

    # Modern menus may be rendered in a portal outside the navigation element.
    menus = page.locator(ME_MENU)
    signout_name = re.compile(r"^sign out$", re.I)
    signout = page.get_by_text(signout_name).or_(page.get_by_role("menuitem", name=signout_name)).or_(
        page.get_by_role("button", name=signout_name),
    )
    popup = page.locator("[role='menu'], [role='dialog'], .artdeco-dropdown__content").filter(has=signout, visible=True)
    if trigger.count() == 1:
        popup_id = trigger.get_attribute("aria-controls", timeout=750)
        if popup_id and re.fullmatch(r"[\w:.-]+", popup_id):
            popup = popup.or_(page.locator(f"[id={json.dumps(popup_id)}]").filter(visible=True))
    menus = menus.or_(popup)

    own_action = re.compile(r"^view (?:my )?profile(?:\s+.*)?$", re.I)
    links = menus.get_by_role("link", name=own_action).or_(menus.get_by_role("menuitem", name=own_action)).or_(
        menus.locator("a[data-control-name='nav.settings_view_profile'], a[data-view-name='view-profile']")
    )
    cards = None
    if path == "/feed":
        cards = page.locator(SELF_CARD).filter(visible=True)
        links = links.or_(cards.locator("a[href*='/in/']"))

    def identities():
        urls = links.filter(visible=True).evaluate_all("(items) => items.map(item => item.href)")
        return {identity for url in urls if url and (identity := member_identity(url))}

    members = identities()
    if not members and open_menu and trigger.count() == 1 and not popup.count():
        if trigger.get_attribute("aria-expanded", timeout=750) != "true":
            trigger.click(timeout=1000)
            members = identities()
    if not members:
        return None, "Signed-in navigation found. Waiting for an identifiable self-profile link."
    if len(members) != 1:
        return None, "Conflicting self-profile links found. Waiting for one verified account."

    names = menus.locator(PROFILE_NAME)
    if cards is not None:
        names = names.or_(cards.locator(PROFILE_NAME))
    names = {" ".join(text.split()) for text in names.filter(visible=True).all_text_contents() if text.strip()}
    name = next(iter(names)) if len(names) == 1 else None
    if page.url != page_url:
        return None, "The browser changed pages during verification. Checking the new page."
    return {"identity": members.pop(), "name": name[:120] if name else None}, "Authenticated self-profile verified."


def inspect_account(page):
    account, _ = _account_evidence(page, open_menu=True)
    return account


def wait_for_account(applier, stop, timeout, page=None, navigation=None):
    deadline = time.monotonic() + timeout
    next_menu_open = {}
    last_message = None
    while not stop.is_set() and time.monotonic() < deadline:
        if navigation and navigation.get("failure"):
            raise RuntimeError(navigation["failure"])
        candidates = [page] if page is not None else applier.browser_context.pages
        pages = [candidate for candidate in candidates if not candidate.is_closed()]
        if not pages:
            print("LinkedIn verification stopped because the browser closed.")
            return None
        message = None
        for candidate in pages:
            now = time.monotonic()
            key = (candidate, candidate.url)
            open_menu = now >= next_menu_open.get(key, 0)
            if open_menu:
                next_menu_open[key] = now + 3
            try:
                account, message = _account_evidence(candidate, open_menu)
            except PlaywrightError:
                message = "Waiting for the browser to finish navigating or loading the account menu."
                continue
            if account:
                print(f"LinkedIn verification: {message}")
                return account
        if message and message != last_message:
            print(f"LinkedIn verification: {message}")
            last_message = message
        try:
            pages[0].wait_for_timeout(500)
        except PlaywrightError:
            continue
    if not stop.is_set():
        print("LinkedIn verification timed out. " + (last_message or "No verified account was found."))
    return None


def _navigate(applier, stop, url, timeout, *, verify=False):
    page = applier.page
    navigation = {}

    def main_document(request):
        return (request.is_navigation_request() and request.frame == page.main_frame
                and urlsplit(request.url).netloc in PRIVATE_HOSTS)

    def response_received(response):
        if main_document(response.request):
            reason = _response_failure(response.status)
            navigation["failure"] = f"LinkedIn HTTP {response.status}. {reason}" if reason else None

    def request_failed(request):
        if main_document(request) and request.failure != "net::ERR_ABORTED":
            navigation["failure"] = _network_failure(request.failure)

    page.on("response", response_received)
    page.on("requestfailed", request_failed)
    try:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000 if verify else 60000)
        except PlaywrightError as error:
            raise RuntimeError(navigation.get("failure") or _network_failure(error)) from None
        return wait_for_account(applier, stop, timeout, page=page if verify else None, navigation=navigation)
    finally:
        page.remove_listener("response", response_received)
        page.remove_listener("requestfailed", request_failed)


def connect_account(applier, stop, timeout=LOGIN_TIMEOUT_SECONDS):
    applier.start_session()
    print(f"Sign in on LinkedIn in the browser window and complete any checks there. Verification will wait up to {timeout} seconds.")
    return _navigate(applier, stop, LOGIN_URL, timeout)


def verify_account(applier, stop, identity):
    applier.start_session()
    account = _navigate(applier, stop, FEED_URL, 12, verify=True)
    if account is not None and account["identity"] != identity:
        print("LinkedIn verification: The signed-in profile differs from the saved account.")
        return False
    return account is not None
