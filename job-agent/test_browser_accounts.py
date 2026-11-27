"""Exercise LinkedIn account verification on isolated, offline Chromium profiles."""
import tempfile
import unittest
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from browser_accounts import FEED_URL, LOGIN_URL, connect_account, inspect_account, verify_account, wait_for_account

FEED = """<!doctype html><html><body>
<nav id="global-nav"><div class="global-nav__me">
  <button aria-expanded="false" onclick="this.setAttribute('aria-expanded','true'); document.querySelector('#profile').hidden=false">Me</button>
  <section id="profile" hidden>
    <p class="global-nav__me-name"></p><a id="member" href="#">View Profile</a>
  </section>
</div></nav>
<script>
const name = localStorage.getItem("fixture-member");
if (!name) { document.querySelector("nav").remove(); }
else {
  document.querySelector(".global-nav__me-name").textContent = name;
  document.querySelector("#member").href = "/in/" + name.toLowerCase();
}
</script></body></html>"""

PORTAL_FEED = """<!doctype html><html><body>
<header><nav><button aria-label="Account menu" aria-controls="member-popup"
  onclick="if (!this.dataset.clicked) { this.dataset.clicked='1'; setTimeout(openMenu, 750); }">Profile</button></nav></header>
<main><a href="/in/feed-author/">Another person's feed post</a></main>
<script>
function openMenu() {
  const slug = localStorage.getItem("fixture-member").toLowerCase();
  const name = localStorage.getItem("fixture-member");
  document.body.insertAdjacentHTML("beforeend",
    '<div id="member-popup" role="menu"><p data-testid="account-name">' + name + '</p>' +
    '<a href="/in/' + slug + '/?trk=nav">View Profile</a>' +
    '<a href="/in/' + slug + '/">View My Profile</a><button>Sign out</button></div>');
}
</script></body></html>"""


class FixtureBrowser:
    def __init__(self, playwright, directory, name, feed=FEED, complete_login=True):
        self.playwright = playwright
        self.directory = directory
        self.name = name
        self.feed = feed
        self.complete_login = complete_login
        self.browser = None
        self.browser_context = None

    def start_session(self):
        if self.browser_context:
            return
        if self.directory is None:
            self.browser = self.playwright.chromium.launch(headless=True)
            self.browser_context = self.browser.new_context(offline=True)
            self.page = self.browser_context.new_page()
        else:
            self.browser_context = self.playwright.chromium.launch_persistent_context(
                user_data_dir=self.directory, headless=True, offline=True,
            )
            self.page = self.browser_context.pages[0]
        self.browser_context.route("**/*", self.route)

    def route(self, route):
        path = urlsplit(route.request.url).path
        if route.request.url == LOGIN_URL:
            # Synthetic actions model a person completing login and a challenge.
            html = "<h1>Sign in</h1><input type='password'>"
            if self.complete_login:
                html += "<script>setTimeout(() => location.href='/checkpoint/', 750)</script>"
        elif path == "/checkpoint/":
            html = (f"<h1>Security check</h1><script>setTimeout(() => {{localStorage.setItem('fixture-member', "
                    f"{self.name!r}); location.href='/feed/';}}, 750)</script>")
        elif path in {"/feed/", "/jobs/"}:
            html = self.feed
        else:
            return route.abort()
        route.fulfill(content_type="text/html", body=html)

    def stop_session(self):
        if self.browser_context:
            self.browser_context.close()
            self.browser_context = None
        if self.browser:
            self.browser.close()
            self.browser = None


class BrowserAccountTests(unittest.TestCase):
    def test_only_verified_feed_is_accepted_and_sessions_are_isolated(self):
        with tempfile.TemporaryDirectory() as temp, sync_playwright() as playwright:
            alpha = FixtureBrowser(playwright, Path(temp) / "alpha", "Alpha")
            beta = FixtureBrowser(playwright, Path(temp) / "beta", "Beta", feed=PORTAL_FEED)
            try:
                alpha.start_session()
                alpha.page.goto(LOGIN_URL)
                self.assertIsNone(inspect_account(alpha.page))
                alpha.page.wait_for_url("**/checkpoint/")
                self.assertIsNone(inspect_account(alpha.page))
                alpha.page.wait_for_url(FEED_URL)
                self.assertEqual(inspect_account(alpha.page), {"identity": "alpha", "name": "Alpha"})
                alpha.stop_session()

                self.assertEqual(connect_account(beta, Event(), timeout=12), {"identity": "beta", "name": "Beta"})
                beta.stop_session()
                self.assertTrue(verify_account(alpha, Event(), "alpha"))
                self.assertFalse(verify_account(beta, Event(), "alpha"))
                self.assertTrue(verify_account(beta, Event(), "beta"))
                beta.page.goto("https://www.linkedin.com/jobs/")
                self.assertEqual(wait_for_account(beta, Event(), 4, page=beta.page)["identity"], "beta")
            finally:
                alpha.stop_session()
                beta.stop_session()

    def test_timed_out_login_and_unverified_feed(self):
        with sync_playwright() as playwright:
            feed = "<header><nav><button>Me</button></nav></header><main><a href='/in/another/'>Another Person</a></main>"
            browser = FixtureBrowser(playwright, None, "Unknown", feed=feed, complete_login=False)
            try:
                self.assertIsNone(connect_account(browser, Event(), timeout=1))
                browser.page.goto(FEED_URL)
                self.assertIsNone(inspect_account(browser.page))
                browser.page.set_content("""<header><nav><button>Me</button></nav></header>
                    <div data-testid='account-menu'><a href='/in/one/'>View Profile</a>
                    <a href='/in/two/'>View My Profile</a></div>""")
                self.assertIsNone(inspect_account(browser.page))
                browser.page.set_content("""<header><nav><button>Me</button></nav></header>
                    <aside data-view-name='identity-module'>
                      <a class='profile-card-name' href='/in/unknown/'>Fixture Account</a>
                    </aside><main><a href='/in/another/'>Someone else</a></main>""")
                self.assertEqual(inspect_account(browser.page), {"identity": "unknown", "name": "Fixture Account"})
            finally:
                browser.stop_session()


if __name__ == "__main__":
    unittest.main()
