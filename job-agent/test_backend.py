"""Local smoke test for the uploaded job-agent project. No live applications."""
import json
import tempfile
from datetime import datetime
from pathlib import Path

from analyzer import ResumeAnalyzer
from searcher import JobSearcher
from cover_letter import CoverLetterGenerator
from applier import JobApplier
from playwright.sync_api import sync_playwright
from PyPDF2 import PdfWriter
from PyPDF2.generic import DecodedStreamObject, DictionaryObject, NameObject
import schedule
from scheduler import RUN_TIMES

ROOT = Path(__file__).resolve().parent
FIXTURE = '''<!doctype html><html><head><title>Local job demo</title></head>
<body><h1>Local test job board (fictional)</h1>
<div class="job-card-container">Demo Python Developer</div>
<button class="jobs-apply-button--top-card" onclick="document.querySelector('#modal').hidden=false">Easy Apply</button>
<div id="modal" class="jobs-easy-apply-content" hidden>
  <section id="one"><label for="firstName">First name</label><input id="firstName" type="text">
  <label for="lastName">Last name</label><input id="lastName" type="text">
  <label for="email">Email</label><input id="email" type="email">
  <label for="phoneNumber">Phone</label><input id="phoneNumber" type="tel">
  <button onclick="document.querySelector('#one').hidden=true;document.querySelector('#two').hidden=false">Next</button></section>
  <section id="two" hidden><h2>Resume</h2>
  <input id="resume-file" type="file" accept="application/pdf" hidden onchange="receiveResume(this)">
  <input type="file" aria-label="Certificate" hidden>
  <button onclick="document.querySelector('#resume-file').click()">Upload resume</button>
  <p id="required">A resume is required</p><p id="attachment" hidden></p>
  <label>Cover letter<textarea></textarea></label>
  <button onclick="reviewApplication()">Review</button></section>
  <section id="three" hidden><button onclick="document.querySelector('#modal').hidden=true;document.querySelector('#confirmed').hidden=false">Submit application</button></section>
</div><p id="confirmed" hidden>Demo application received</p>
<script>
function receiveResume(input) {
  const file = input.files[0];
  input.value = '';
  setTimeout(() => {
    const attachment = document.querySelector('#attachment');
    attachment.textContent = file.name;
    attachment.dataset.size = file.size;
    attachment.hidden = false;
    document.querySelector('#required').hidden = true;
  }, 800);
}
function reviewApplication() {
  window.reviewAttempts = (window.reviewAttempts || 0) + 1;
  if (!document.querySelector('#required').hidden) return;
  document.querySelector('#two').hidden = true;
  document.querySelector('#three').hidden = false;
}
</script></body></html>'''


def write_demo_resume(path):
    writer = PdfWriter()
    writer.add_blank_page(300, 300)
    page = writer.pages[0]
    page[NameObject('/Resources')] = DictionaryObject({
        NameObject('/Font'): DictionaryObject({NameObject('/F1'): DictionaryObject({
            NameObject('/Type'): NameObject('/Font'),
            NameObject('/Subtype'): NameObject('/Type1'),
            NameObject('/BaseFont'): NameObject('/Helvetica'),
        })}),
    })
    stream = DecodedStreamObject()
    stream.set_data(b'BT /F1 12 Tf 24 240 Td (Demo Candidate) Tj ET')
    page[NameObject('/Contents')] = stream
    writer.write(path)


def main():
    resume = ROOT / 'resume' / 'Datascienceresume.pdf'
    if not resume.is_file():
        raise SystemExit(f'Missing resume: {resume}')
    analyzer = ResumeAnalyzer(str(resume))
    analysis = analyzer.analyze()
    assert analysis['top_skills'], 'No recognized skills found in resume'
    print('PASS: resume analysis:', analysis['top_skills'])
    role = 'Data Scientist'
    searcher = JobSearcher()
    jobs = searcher.search_jobs(role, 'India')
    assert jobs and jobs[0]['url'].startswith('https://www.linkedin.com/jobs/search/')
    print('PASS: search URL generation (no network request)')
    match = analyzer.match_job('Python, SQL and machine learning', analysis)
    assert 0 <= match['score'] <= 100
    print('PASS: matching:', match)
    letter = CoverLetterGenerator('Demo Candidate', analysis['top_skills']).generate(role, 'Demo Company', 'Python and SQL')
    assert role in letter
    print('PASS: cover letter template')
    # Validate schedule registration without calling the real app.
    test_scheduler = schedule.Scheduler()
    for value in RUN_TIMES:
        test_scheduler.every().day.at(value).do(lambda: None)
    assert len(test_scheduler.jobs) == len(RUN_TIMES)
    print('PASS: schedule registration:', RUN_TIMES)
    with tempfile.TemporaryDirectory() as temp:
        fixture = Path(temp) / 'demo_job.html'
        dummy_resume = Path(temp) / 'demo_resume.pdf'
        write_demo_resume(dummy_resume)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=False)
            try:
                context = browser.new_context(offline=True)
                # No external requests or real account session.
                context.route('http://**/*', lambda route: route.abort())
                context.route('https://**/*', lambda route: route.abort())
                agent = JobApplier(use_tor=False)
                agent.browser_context = context
                agent.page = context.new_page()
                applicant = {
                    'name': 'Demo Candidate', 'email': 'demo@example.invalid',
                    'phone': '0000000000', 'cover_letter': letter,
                }
                for input_id in ('resume-file', 'file-control'):
                    fixture.write_text(FIXTURE.replace('resume-file', input_id), encoding='utf-8')
                    result = agent.apply_to_job(fixture.as_uri(), str(dummy_resume), applicant)
                    page = agent.page
                    assert result and page.locator('#confirmed').is_visible(), 'Local submission did not complete'
                    assert page.locator('#firstName').input_value() == 'Demo'
                    assert page.locator('#lastName').input_value() == 'Candidate'
                    assert page.locator('#email').input_value() == 'demo@example.invalid'
                    assert page.locator('#phoneNumber').input_value() == '0000000000'
                    assert page.locator('#attachment').text_content() == dummy_resume.name
                    assert page.locator('#attachment').get_attribute('data-size') == str(dummy_resume.stat().st_size)
                    assert page.locator('input[aria-label="Certificate"]').evaluate('(el) => el.files.length') == 0
                    assert page.locator('textarea').input_value() == letter
                    assert page.evaluate('window.reviewAttempts') == 1, 'Review was clicked before the upload was confirmed'
                    print(f'PASS: confirmed resume upload through hidden {input_id}, Next, Review and local submission')

                fixture.write_text(FIXTURE.replace(
                    "attachment.textContent = file.name;", "attachment.textContent = 'Resume upload failed';",
                ), encoding='utf-8')
                assert not agent.apply_to_job(fixture.as_uri(), str(dummy_resume), applicant)
                assert page.evaluate('window.reviewAttempts') is None, 'Review advanced after a rejected upload'
                print('PASS: a rejected resume prevents advancement')
            finally:
                browser.close()
    # Separate test log, never modify the existing real application log.
    log = ROOT / 'data' / 'demo_applied_jobs.json'
    log.parent.mkdir(exist_ok=True)
    log.write_text(json.dumps({'demo-job': {'title': role, 'applied_at': datetime.now().isoformat(), 'test_only': True}}, indent=2), encoding='utf-8')
    print('PASS: local demo tracking:', log)
    print('All local smoke checks passed. No real job application was submitted.')


if __name__ == '__main__':
    main()
