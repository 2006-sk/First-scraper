# LinkedIn candidate search MVP (custom Selenium)

## Prerequisites

- Python 3.10+
- **Browser for Selenium** — set `SELENIUM_BROWSER` in `.env` (default **`chrome`**):
  - **`chrome`** (recommended) — install [Google Chrome](https://www.google.com/chrome/). `webdriver-manager` downloads a matching ChromeDriver. Fewer macOS permission issues than Safari.
  - **`safari`** — macOS only. **Two separate steps** (doing only `safaridriver --enable` is *not* enough):
    1. **Safari UI:** **Safari → Settings** (⌘,) → **Developer** tab → turn on **“Allow remote automation”**.  
       If there is no **Developer** tab: **Advanced** → enable **“Show features for web developers”**, quit Safari, reopen **Settings**, then open **Developer** and enable **“Allow remote automation”**.  
       On some versions you may also use the menu bar: **Develop → Allow Remote Automation** (only if the **Develop** menu is visible).
    2. **Terminal (once):** `sudo safaridriver --enable`
    3. **Quit Safari completely** (⌘Q), then run the scraper again.
  - If Safari still shows *Could not create a session … Allow remote automation* after the above, use **`SELENIUM_BROWSER=chrome`** and Chrome instead.
- **[No database server]** — data is stored in a **SQLite file** on your laptop (`./data/linkedin_ranker.db`). No Docker, no MySQL username/password.
- [Ollama](https://ollama.com/) installed and a model pulled (match `OLLAMA_MODEL` in `.env`)

## Setup

```bash
cd linkedin-scraper-custom
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

The first time the app connects, it creates the `data/` folder and the database file automatically.

Check that the DB file works:

```bash
python3 scripts/check_db.py
```

You should see `OK — database is connected` and `storage: ./data/linkedin_ranker.db` (or similar).

Pull the Ollama model (example):

```bash
ollama pull llama3.2
```

## Run services

1. **Ollama** (for ranking): on macOS the **Ollama app** usually starts the API on `http://127.0.0.1:11434` automatically. You **do not** need a second `ollama serve` in a terminal.

   - If `ollama serve` says **`bind: address already in use`**, that is normal: a server is **already running**. Skip `ollama serve` and continue (e.g. run `ollama pull …` if you have not pulled your model yet).
   - Only run `ollama serve` yourself if nothing is listening on port `11434` (e.g. you quit the Ollama app).

2. **API** — from `linkedin-scraper-custom`:

   ```bash
   uvicorn app.api.main:app --reload --host 0.0.0.0 --port 8000
   ```

## Where scraping happens (in code)

1. **`app/scraper/linkedin_scraper.py`** — `scrape_people_search()` opens the people search URL, waits for results, then **`_parse_cards()`** reads names, headlines, and `/in/…` profile URLs from the page.
2. **`app/api/routes.py`** — `POST /search` calls that scraper, saves rows to SQLite, then **`app/ranking/ollama_ranker.py`** ranks them.

LinkedIn changes their HTML often; if you see the results page but get “no profiles parsed”, the selectors in `linkedin_scraper.py` may need another tweak.

### DOM snapshots (debugging)

If parsing returns **zero** rows, the scraper saves **`data/debug/linkedin_zero_rows_after_parse_*.html`** (when `LINKEDIN_SAVE_DOM_ON_EMPTY=true`, default). Open that file in Chrome to inspect the real DOM and adjust selectors / JS in `linkedin_scraper.py`.

Set `LINKEDIN_SAVE_DOM_ALWAYS=true` in `.env` to also save **`linkedin_before_parse_*.html`** on every run (larger files).

If you see **504** (“search results did not load in time”), LinkedIn was slow or the UI never showed any `/in/` links. Increase **`LINKEDIN_RESULTS_WAIT_SECONDS`** (e.g. `220`) in `.env`, and open **`linkedin_wait_results_timeout_*.html`** in `data/debug/` (saved automatically on that timeout).

### Raw HTML only (no parsing, no Ollama)

Capture the people-search page as the browser sees it, then design selectors offline:

```bash
python3 scripts/run_e2e_local.py --raw --company Google --role "Software Engineer Intern"
# or
python3 scripts/dump_linkedin_raw.py --company Google --role "Software Engineer Intern"
```

With the API running: `curl -s -X POST http://127.0.0.1:8000/search/raw -H "Content-Type: application/json" -d '{"company":"Google","role":"Software Engineer Intern"}'`

Files in **`data/debug/`**: **`raw_people_search_<timestamp>.html`**, **`raw_people_search_latest.html`**, **`raw_people_search_<timestamp>.meta.json`**. Adjust **`LINKEDIN_RAW_CAPTURE_WAIT_SECONDS`** if the snapshot is taken before results paint.

## Advanced (optional)

If you later use MySQL or Postgres instead, set `DATABASE_URL` in `.env` and install the matching driver (e.g. `pymysql`, `psycopg2-binary`). The default SQLite setup does not need any of that.

## Test

### Easiest end-to-end (browser + Enter in the same terminal)

From a normal terminal (so LinkedIn login can use **Enter** after you sign in):

```bash
# Ensure Ollama is running (macOS: open the Ollama app — no need for ollama serve if port 11434 is already in use)

# Run the full pipeline (no separate uvicorn needed)
cd linkedin-scraper-custom
python3 scripts/run_e2e_local.py --company Google --role "Software Engineer Intern"
```

Your browser (Chrome or Safari per `.env`) opens → log in to LinkedIn → when the terminal says so, press **Enter** → wait for scrape, DB, and ranking.

### Via HTTP (uvicorn + curl)

When you call `/search`, your configured browser opens. Log in to LinkedIn in that window, then press **Enter** in the terminal where **uvicorn** runs (must be a real TTY, not some background runners).

```bash
curl -s -X POST http://localhost:8000/search \
  -H "Content-Type: application/json" \
  -d '{"company":"Google","role":"Software Engineer Intern"}' | jq
```

## Health

```bash
curl -s http://localhost:8000/health
```
