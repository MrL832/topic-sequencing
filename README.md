# Prior Knowledge Lookup

**A quick way to see what pupils need to already know before you teach a unit.**

Pick your subject, find the unit you're about to teach, and get a one-glance
checklist of the prior knowledge it assumes — plus a map of how that unit fits
into the wider curriculum.

▶ **Open the tool: <https://mrl832.github.io/topic-sequencing/>**

Curriculum data comes from the
[Oak National Academy curriculum](https://open-api.thenational.academy/) and is
refreshed automatically, so the site always reflects the latest published units.

---

## Using the tool

### Quick start

1. **Choose a subject** from the *Subject* dropdown.
2. **Narrow it down** with the *Key Stage* dropdown and/or the *Search units &
   topics* box (try `variables`, `iteration` or `networks`). The **Units** list
   on the left updates as you type; the number in the pill shows how many match.
3. **Select a unit** from the **Units** list. Its details appear on the right.

### What you'll see for a unit

**Required Prior Knowledge** — the checklist of what pupils should already know
before you start. Use it as a quick readiness check at the start of a sequence,
or to plan a recap lesson.

**Curriculum Thread Progression** — an interactive map of how this unit connects
to others:

- **Direct Prerequisites → Current Unit → Immediate Next Steps** shows the units
  that feed into this one and the units it leads on to.
- Use the **Immediate Steps / Full KS1–KS4 Map** toggle to switch between the
  nearest stepping stones and the complete thread across all year groups.
- Use the **curriculum thread** pills (e.g. *Algorithms*, *Networks*) to focus
  the map on a single strand when a unit belongs to more than one.
- **Click any unit** in the map to jump straight to its own detail page — handy
  for tracing a whole progression.
- Unit cards show their year group, and a **Step X of Y** badge places the
  current unit within its thread. **+N earlier / later units** pills reveal more
  when the map is collapsed.

**Unit Summary & Lesson Sequence** — the unit description, *Why this, why now*,
the national curriculum content it covers, and a collapsible lesson list.

### Copy the checklist

Use **Copy Prior Knowledge Checklist** to copy the prior knowledge as a ready-to-
paste Markdown checklist (with tick boxes and a source line) — ideal for dropping
into a scheme of work, lesson plan or email. The button briefly confirms when the
copy has succeeded.

### Tips for planning

- **Search by prior-knowledge wording.** The search box also matches the text of
  the prior knowledge points, so you can find every unit that depends on a
  particular idea.
- **Trace a progression backwards.** From any unit, click back through the
  *Direct Prerequisites* to see the full build-up of knowledge.
- **Check the sync date** in the footer: it shows when the curriculum data was
  last refreshed from Oak.

---

## For site administrators

The rest of this document covers how the site is built and deployed. You only
need it if you are setting the tool up or maintaining it — teachers can ignore
it.

### How it works

```
GitHub Actions  ──(OAK_API_KEY secret)──▶  scripts/fetch_oak_data.py
                                                   │  writes static JSON
                                                   ▼
                                            data/*.json  ──▶  index.html + app.js
                                                              (GitHub Pages)
```

- The **front end** is plain HTML/CSS/JS with no framework and no build step.
- The **build pipeline** runs a Python script that authenticates with the Oak API
  and saves clean JSON into `data/`.
- The `OAK_API_KEY` lives only in GitHub Secrets (or a local `.env`) and is sent
  solely as an `Authorization: Bearer` header. It is never written to disk.

Generated `data/*.json` files are git-ignored — they are produced fresh on every
run and uploaded with the Pages artifact.

### First-time setup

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

### Local development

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

### Choosing which subjects to fetch

By default the build fetches a core set of subjects — **Computing, Maths,
Science, English and Design & Technology** (across Key Stages 1–4). Override it
on the command line with comma- or space-separated slugs, or `all`:

```bash
# Comma-separated slugs
python scripts/fetch_oak_data.py --subjects computing,maths,science

# Every subject the API exposes
python scripts/fetch_oak_data.py --subjects all

# Space-separated also works, and you can limit the key stages
python scripts/fetch_oak_data.py --subjects computing maths --key-stages ks1 ks2
```

Each subject is written to its own file (`data/<subject>.json`) and listed in
`data/subjects.json`, so the front end only downloads a subject's file when the
teacher selects it. Change the `DEFAULT_SUBJECTS` / `DEFAULT_KEY_STAGES` lists
near the top of [`scripts/fetch_oak_data.py`](scripts/fetch_oak_data.py) to change
what runs automatically. Any subject slug returned by `GET /subjects` works
(e.g. `computing`, `maths`, `science`, `english`, `history`, `geography`).

When triggering the workflow manually you can also type the subject list into the
**subjects** input (e.g. `computing,maths` or `all`) without editing code.

### What the data looks like

Running the script writes three kinds of file into `data/`:

| File | Contents |
| --- | --- |
| `data/subjects.json` | Subjects + key stages for the dropdowns, plus `generatedAt`. |
| `data/<subject>.json` | Every unit with its prior knowledge, thread progression, summary and lesson list. |
| `data/last_updated.json` | Sync timestamp and unit counts (used by the footer badge). |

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

### Project structure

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

### Security notes

- `OAK_API_KEY` is read from the environment only and is **never** committed,
  bundled, or embedded in any generated file.
- `.gitignore` excludes `.env`, `__pycache__/`, tooling caches, and the generated
  `data/*.json`.
- All API access happens in GitHub Actions at build time; the deployed site only
  ever serves static JSON.
