# 🤖 Autonomous AI Job Application Agent (`aiagent`)

An autonomous Python agent built to automate the end-to-end job hunting and application process. It parses and analyzes your resume, hunts for relevant tech roles (Web Development & Data Science), tailors custom cover letters, and autonomously applies using browser automation (Playwright).

---

## 🚀 Features

- **Resume Analyzer**: Extracts key skills, experience, and domain strengths from PDF resumes (`PyPDF2`).
- **Targeted Job Search**: Searches for relevant openings across key domains:
  - **Web Development**: Frontend, Backend, Full Stack, React, Node.js, MERN Stack.
  - **Data Science**: Data Scientist, Data Analyst, Python Developer, Machine Learning, Generative AI.
- **Dynamic Cover Letter Generator**: Generates customized cover letters tailored to each job description and company.
- **Autonomous Job Applier**: Uses Playwright with stealth configurations (`playwright-stealth`) and persistent browser sessions to navigate and submit applications.
- **Proxy & Tor Integration**: Support for IP rotation and Tor socks proxies for stealthy browsing.
- **Automated Scheduler**: Runs autonomous application hunting rounds at scheduled intervals throughout the day.

---

## 📁 Project Structure

```text
aiagent/
├── job-agent/
│   ├── analyzer.py        # Resume parser & skill extractor
│   ├── app.py             # Main entrypoint & autonomous application loop
│   ├── applier.py         # Playwright automation & form filler
│   ├── cover_letter.py    # Dynamic cover letter generation
│   ├── proxy_manager.py   # Tor and proxy management
│   ├── requirements.txt   # Python dependencies
│   ├── scheduler.py       # Automated daily execution scheduler
│   ├── searcher.py        # Job board scraper & query generator
│   ├── resume/            # Resumes directory
│   └── data/              # Applied jobs logs and session data
├── .gitignore
└── README.md
```

---

## 🛠️ Setup & Installation

### Windows dashboard and screening assistant

From the repository root, use PowerShell. The existing Windows Python 3.15 x64 environment has compatible wheels. A fresh checkout can create the virtual environment with `py -3.15 -m venv venv` after entering `job-agent`.

```powershell
cd .\job-agent
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -m playwright install chromium
.\venv\Scripts\python.exe -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2', trust_remote_code=False)"
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
.\venv\Scripts\python.exe .\frontend_server.py
```

Open [the local dashboard](http://127.0.0.1:5000/). First-time installations need a persistent Flask signing secret as described in [Local dashboard accounts](job-agent/LOCAL_ACCOUNTS.md). Keep the existing secret on upgrades.

In the private `.env`, set `AI_ENABLED=true`, `LLM_PROVIDER=gemini`, and `GEMINI_API_KEY` to your server-side Gemini API key. Set `GEMINI_MODEL` to a text model available to your account. The default is `gemini-3.5-flash-lite`. Flask and its worker read the project .env for each AI operation. Explicit AI settings in the file take precedence over shell values. Use Test Connection to refresh the status and verify the current configuration. The server bounds retries and timeouts with `LLM_MAX_RETRIES` and `LLM_TIMEOUT`. Each applicant separately enables cloud processing under **AI Settings** and can test connectivity there. Resume extraction sends up to 18,000 characters of resume text when requested. Screening sends the question, options and selected evidence. The model download uses public model files only. [Google SDK](https://ai.google.dev/gemini-api/docs/libraries) · [Gemini models](https://ai.google.dev/gemini-api/docs/models)

### Using the assistant

1. Save the applicant profile and upload a text-based PDF. **Analyze Resume** proposes skills and, with cloud processing enabled, categorized excerpts. Review an excerpt, edit its category text, and choose **Confirm and save facts**. Keep employment, internships, and academic and personal projects in their respective categories.
2. In **AI Screening Assistant**, paste a LinkedIn question and supply its actual options. Automatic retrieval prepares it on paste or after leaving an edited field. Copy the answer into Chromium. For authorized job records, an optional `screening_questions` array can supply the question text, field type and options when the worker reaches manual review.
3. Choose **Save to memory** when approving an answer and select general, company or job scope. To verify a corresponding structured fact, select its separate confirmation box. Under **Answer Memory**, correct, delete or explicitly promote an older scoped answer to general applicant information.
4. Under **Intelligent Answer Reuse**, choose when to retrieve automatically, use approved memory, match equivalent questions, or use Gemini. Cloud use also requires the applicant’s separate consent. A saved preference can preselect the save checkbox. Each new memory still requires approval.
5. Open **Try a local application form** to exercise the two-step fixture. Known answers fill and advance automatically. Clarify an unresolved field or review a generated suggestion, then inspect the consolidated answers and sources. The final button confirms a local demonstration.
6. First-party form integrations can call the authenticated, CSRF-protected `POST /api/ai/screening/suggest` with `integration: "first_party_form"`, `question`, `answer_type`, `options`, `context` (company), `job_id` and `automatic: true`. Honor `skipped`. Only transfer an `auto_fill: true` answer into the corresponding empty, valid control of a form you are authorized to fill. For other results, show the returned source, evidence and review controls. Keep submission under applicant control.

Known paraphrases can resolve locally. For unfamiliar phrasing, the assistant ranks eligible approved questions using embeddings or keyword retrieval. With consent, Gemini checks equivalence and then validates the approved answer independently. Saved answers more than 90 days old require reconfirmation. Profile, resume, or relevant fact changes can also invalidate reuse. Existing job-scoped memories retain their scope after migration. Review tokens expire after 30 minutes.

### Storage, retrieval and scoring

Migration happens automatically on first use. A private `assistant.sqlite3` in each existing dashboard user's directory stores confirmed facts, cloud consent, approved answers, vectors and consumed approval IDs. Stop the server before backing up the accounts directory. Existing website sessions, resumes, and Chromium profiles use their existing storage.

Exact profile fields, verified experience and applicable exact approved answers take precedence. Local MiniLM embeddings rank candidate evidence using cosine similarity. When model files are unavailable the service uses token overlap. `RETRIEVAL_THRESHOLD` controls the minimum score (default 0.22). Only a small set of relevant records reaches Gemini. Answer format, returned options and evidence references are checked locally, followed by a separate model support check. The applicant resolves uncertainties and contradictions.

The compatibility panel reports identified posting criteria with two points for each supported requirement and one for each supported preference, divided by available points. Unverified criteria are marked as needing evidence. Semantic neighbors are shown as related evidence for review. The original resume keyword overlap is also displayed. Compatibility never controls application selection. Job-specific letters use the retrieved facts and a support check, with the reviewed template available on provider failure.

### Local verification

On this Windows installation the Python packages installed successfully, but Application Control blocked PyTorch from loading `torch/lib/shm.dll` (WinError 4551). The dashboard reports **Local keyword fallback**. Semantic search needs a host on which the PyTorch runtime is permitted and the MiniLM weights have been cached. Changing Python versions alone does not resolve an operating-system policy block.

From `job-agent`, run `.\venv\Scripts\python.exe -B -m unittest discover -v`. The tests use temporary accounts, synthetic applicants, mocked providers and local Chromium fixtures. To try memory manually, enter a question with a location, approve an answer with **Save to memory**, and analyze it again. Change the location or polarity and inspect the supporting evidence.

### 1. Prerequisites
- Python 3.9+ installed
- Chromium browser dependencies for Playwright

### 2. Clone the Repository
```bash
git clone https://github.com/Prathamsharma2/aiagent.git
cd aiagent
```

### 3. Install Dependencies
```bash
cd job-agent
pip install -r requirements.txt
playwright install chromium
```

---

## ⚙️ Configuration & Usage

### 1. Add Your Resume
Place your resume PDF inside the `job-agent/resume/` folder (e.g. `Datascienceresume.pdf` or `WebDresume.pdf`).

### 2. Update Personal Details
For standalone runs, set the APPLICANT_FIRST_NAME, APPLICANT_LAST_NAME, APPLICANT_EMAIL and APPLICANT_PHONE environment variables in PowerShell. Dashboard runs use the signed-in applicant profile.

### 3. Run the Agent
Run a single application cycle:
```bash
python job-agent/app.py
```

Or start the automated daily scheduler:
```bash
python job-agent/scheduler.py
```

---

## 🛡️ Disclaimer
This tool is built for educational and productivity purposes. Ensure you comply with the terms of service of any job platform or website you interact with.
