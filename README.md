# Prior Knowledge Lookup

A fast, static web app that helps teachers see the **prerequisite prior knowledge**
pupils need before starting a unit. Pick a subject and key stage, search for a
topic, and get a one-glance checklist of what pupils should already know — plus
how the unit fits into the wider curriculum thread.

Curriculum data comes from the
[Oak National Academy Curriculum API](https://open-api.thenational.academy/) and
is downloaded at build time by a GitHub Action, so **no API key ever reaches the
browser**.

## How it works

```
GitHub Actions  ──(OAK_API_KEY secret)──▶  scripts/fetch_oak_data.py
                                                   │  writes static JSON
                                                   ▼
                                            data/*.json  ──▶  index.html + app.js
                                                              (GitHub Pages)
```

- The **front end** is plain HTML/CSS/JS with no framework and no build step.
- The **build pipeline** runs a Python script that authenticates with the Oak API
  and saves clean, minified JSON into `data/`.
- The `OAK_API_KEY` lives only in GitHub Secrets (or a local `.env`) and is sent
  solely as an `Authorization: Bearer` header. It is never written to disk.

Generated `data/*.json` files are git-ignored — they are produced fresh on every
run and uploaded with the Pages artifact.

## First-time setup

1. **Get an Oak API key.** Request one from
   <https://open-api.thenational.academy/>.

2. **Add the key as a repository secret.**
   Go to **Settings → Secrets and variables → Actions → New repository secret**,
   name it `OAK_API_KEY`, and paste the key as the value.

3. **Enable GitHub Pages.**
   Go to **Settings → Pages** and set **Source** to **GitHub Actions**.

4. **Run the first data sync.**
   Open the **Actions** tab, choose **Update curriculum data & deploy** in the
   left sidebar, click **Run workflow**, and confirm. When it finishes, your site
   is live and the footer badge shows when the data was last synced.

After that, the data refreshes automatically every **Sunday at 02:00 UTC** and on
**every push to `main`**.

> Until the first sync runs, the site shows a friendly setup message instead of
> curriculum data — that is expected.

## Local development

```bash
# 1. Install Python dependencies
pip install -r scripts/requirements.txt

# 2. Provide your key locally (never committed — .env is git-ignored)
cp .env.example .env
#   then edit .env and set OAK_API_KEY=your_key_here

# 3. Fetch the curriculum data into ./data
python scripts/fetch_oak_data.py

# 4. Serve the site (fetch() needs a real web server, not file://)
python -m http.server 8000
#   open http://localhost:8000
```

### Fetching other subjects or key stages

The scheduled build currently fetches **Computing only**, so the sync finishes
quickly without hitting Oak's API rate limits. Add more subjects to the
`--subjects` default in
[`.github/workflows/update-and-deploy.yml`](.github/workflows/update-and-deploy.yml)
when you're ready. You can also fetch anything locally with comma- or
space-separated slugs, or `all`:

```bash
# Comma-separated slugs
python scripts/fetch_oak_data.py --subjects computing,maths,science

# Every subject the API exposes
python scripts/fetch_oak_data.py --subjects all

# Space-separated also works, and you can limit the key stages
python scripts/fetch_oak_data.py --subjects computing maths --key-stages ks1 ks2
```

Each subject is written to its own file (`data/<subject>.json`) and listed in
`data/subjects.json`, so the front end only downloads a subject's file
when the teacher selects it. Change the `DEFAULT_SUBJECTS` / `DEFAULT_KEY_STAGES`
lists near the top of [`scripts/fetch_oak_data.py`](scripts/fetch_oak_data.py) to
change what runs automatically. Any subject slug returned by `GET /subjects`
works (e.g. `computing`, `maths`, `science`, `english`, `history`, `geography`).

When triggering the workflow manually you can also type the subject list into
the **subjects** input (e.g. `computing,maths` or `all`) without editing code.

## What the data looks like

Running the script writes four kinds of file into `data/`:

| File | Contents |
| --- | --- |
| `data/subjects.json` | Subjects + key stages for the dropdowns, plus `generatedAt`. |
| `data/<subject>.json` | Every unit with its prior knowledge, thread progression, summary and lesson list. Kept lightweight so the initial page load stays fast. |
| `data/<subject>-details.json` | Companion file with per-unit lesson vocabulary + misconceptions, **lazy-loaded on demand** when a teacher taps a unit (never on initial load). |
| `data/last_updated.json` | Sync timestamp and unit counts (used by the footer badge). |

The details file is only fetched the first time a unit is tapped, then cached in
memory for the rest of the session, so the default sequence view is unaffected.

Each unit in `data/<subject>.json` looks like:

```json
{
  "slug": "programming-subroutines",
  "title": "Programming subroutines",
  "keyStageSlug": "ks4",
  "yearTitle": "Year 10",
  "priorKnowledge": ["Variables can be used to store values in a program."],
  "threadProgression": [
    {
      "threadTitle": "Programming",
      "position": 3,
      "total": 4,
      "priorUnits": [{ "title": "Iteration", "keyStageTitle": "Key Stage 3" }],
      "nextUnits": [{ "title": "Object-oriented programming" }]
    }
  ],
  "lessons": [{ "title": "Structured programs", "order": 1 }]
}
```

And the matching entry in `data/<subject>-details.json` (built from
`GET /api/v1/lessons/{lesson}/summary`, with keywords/misconceptions
de-duplicated across the unit's lessons):

```json
{
  "units": [
    {
      "slug": "programming-subroutines",
      "title": "Programming subroutines",
      "keywords": [
        { "keyword": "subroutine", "description": "A named block of code that can be called repeatedly." }
      ],
      "misconceptions": [
        {
          "misconception": "A subroutine runs automatically when it is defined.",
          "response": "A subroutine only runs when it is called; defining it just names the block."
        }
      ]
    }
  ]
}
```

Pass `--skip-details` to skip the companion files entirely (a fast
sequence-only sync that avoids the extra per-lesson API calls).

## Project structure

```
.
├── .github/workflows/update-and-deploy.yml   # fetch data + deploy to Pages
├── scripts/
│   ├── fetch_oak_data.py                     # API client + JSON builder
│   └── requirements.txt
├── data/                                     # generated JSON (git-ignored) + .gitkeep
├── index.html
├── styles.css
├── app.js
├── .env.example
└── .gitignore
```

## Security notes

- `OAK_API_KEY` is read from the environment only and is **never** committed,
  bundled, or embedded in any generated file.
- `.gitignore` excludes `.env`, `__pycache__/`, tooling caches, and the generated
  `data/*.json`.
- All API access happens in GitHub Actions at build time; the deployed site only
  ever serves static JSON.
