# Gauge

**Make your LLM feature measurable: quality scores, regressions caught in CI, cost and latency per commit.**

Gauge is a small Python library, CLI and self-hostable dashboard. You describe your cases in YAML/JSONL, point it at
your app, and it runs the cases in parallel, traces every LLM call (prompt, output, tokens, latency, cost), scores the
results, stores them per commit and fails the pull request when quality, cost or latency regress against `main`.

**Live:** [dashboard](https://gauge.hamzacodes.dev) (a daily run on a real model, `support-bot-live`; results imported
from Docsift, Stacklight and other projects; the simulated example's passing `main` run and a failing PR run) ·
[the failing demo PR](https://github.com/devhamza246/gauge/pull/1)

**Putting it on a server?** Follow the [quick steps](#quick-steps).

## Quickstart

```bash
pip install git+https://github.com/devhamza246/gauge   # not on PyPI yet
cat > gauge.yml <<'EOF'
name: my-bot
dataset: cases.jsonl              # {"id": "1", "input": "...", "expected": "..."} per line
app: my_package.bot:answer        # def answer(input) -> output
scorers: [{type: exact_match}]
EOF
gauge baseline && git add gauge-baseline.json   # commit once; CI compares every change against it
gauge ci                                         # run + compare; exit 1 on regression, 2 on a setup problem
```

Add the gate to GitHub Actions:

```yaml
- uses: actions/checkout@v4
- uses: devhamza246/gauge@main
  with: { config: gauge.yml }
```

## What a failing PR looks like

A pull request that degrades the prompt in [`examples/support_bot/prompts.py`](examples/support_bot/prompts.py) fails the
`eval-gate` job and posts this to the PR (also written to the job summary):

> **❌ Gauge: support-bot: REGRESSION DETECTED** · pass rate 90.0% to 0.0% · 90 cases that passed on the baseline now fail.
> Each failing case lists its input, expected value, the model output, every scorer's reason and the traced call
> (tokens, latency, cost, prompt).

See the demo pull request linked from the repository, and `tests/test_store_api_cli.py::test_cli_baseline_then_ci_passes_then_degraded_prompt_fails`,
which reproduces it end to end.

## Concepts

| Piece | What it does |
|---|---|
| **Dataset** | YAML or JSONL. Each case has `id`, `input`, optional `expected`, `rubric`, `context`, `tags`. |
| **App** | Any `def app(input) -> output`, sync or `async`. Return `gauge.AppOutput(output, context=[...])` to expose retrieved RAG passages. |
| **Tracing** | `@observe(model=...)`, `wrap_anthropic(client)`, `wrap_openai(client)` or `record_call(...)` capture prompt, output, tokens, latency and cost per call. The wrappers handle sync and async clients, `stream=True` and Anthropic's `messages.stream(...)`. |
| **Scorers** | Deterministic first: `exact_match`, `contains`, `not_contains`, `regex`, `json_schema`, `field_match`, `max_length`. Then `llm_judge` (rubric) and `rag_faithfulness` (fraction of claims supported by the context). Custom: `{type: python, path: "pkg.mod:fn"}`. |
| **Judge cassettes** | Judge replies are recorded to a JSONL cassette and replayed in CI, so judged suites are free, offline and deterministic. `gauge ci` defaults to replay. A changed output has no recorded reply, so its case is reported as *could not be scored* (a setup problem, with the command to re-record), not as a quality regression. |
| **Storage** | SQLAlchemy: SQLite locally, PostgreSQL when self-hosted. One row per run, one per case with the full trace. |
| **Gate** | `gauge ci` compares with a committed baseline file or the latest `main` run on your server. Limits (`thresholds:` in gauge.yml): pass-rate drop, new failures, deleted or renamed baseline cases (`max_missing_cases`, default 0), cost increase (any cost over a $0 baseline counts), p95 latency increase (relative *and* at least `min_latency_increase_ms`, only between runs from the same environment, local or GitHub Actions), optional absolute floor. Cost is compared per case. The gate fails closed: a `--baseline` file that does not exist, a misspelled limit or scorer setting, or a run where every case crashed never passes (`--allow-missing-baseline` opts out for a first run). Each case has a time limit (`timeout_s`, default 120). |
| **Dashboard** | Streamlit: pass rate, cost and p95 latency per commit, run table, failing cases with their traces. |

Prices live in `gauge/pricing.py` and are overridable per suite (`pricing:` in gauge.yml, USD per million tokens; cache and long-prompt rates are optional keys). A model with no price counts as $0 and the CLI names it.

**Spend cap.** `wrap_anthropic(client, cap=SpendCap(0.01, ledger="spend.json"))` (or `wrap_openai`) enforces a hard
daily cap in USD. Before each call is sent it reserves the worst case (all of `max_tokens`, plus an overestimate of
the input at one token per 3 characters) and raises `BudgetExceeded` if that could cross the cap; the reservation
is then replaced by the real cost. Spend is kept per UTC day in the ledger, so a restart does not reset it. A reservation whose call never reported back is booked at its worst case, and the parts of a client the cap cannot cover (batches, raw requests) raise `UntrackedCall`. Cases the
cap stops are reported as *not evaluated*, never as quality failures. The ledger is locked per access, so several
processes (the daily run and the dashboard) share one cap safely. `hold_back=` keeps part of it for the other process.

**Run it yourself.** On the `support-bot-live` suite the dashboard has a "Run it yourself, live" panel: it runs the 20
tickets on Claude Haiku 5.5 on demand, either from the shared daily allowance (2 runs per visitor per day, with 30% of the cap kept for the daily run; visitors
are told apart by a salted hash of their IP, the address itself is not kept) or with the visitor's own Anthropic
key. A pasted key is used for that one run only: it is held in memory while the run lasts, is not written to the
ledger, a result, a trace or a log, is scrubbed from any error text, and the run does not touch the shared cap.
These runs are shown only to the visitor and are not saved to the database.

## CLI

```
gauge run        run the suite, print results (--out, --db, --server, --tag, --limit)
gauge baseline   write gauge-baseline.json
gauge ci         run, compare with the baseline, write the PR report, exit 1 on regression
gauge compare    compare two results files
gauge calibrate  measure how often the judge agrees with human labels
gauge import     import results from another harness (used for Docsift and Stacklight)
gauge serve      run the ingest/query API
```

## Self-hosting

On any machine with Docker (this repository's own server: [Deploy on a new server](#deploy-on-a-new-server)):

```bash
docker network create ingress_default   # once; the compose file expects it, for a reverse proxy
cp .env.example .env                    # set POSTGRES_PASSWORD and GAUGE_TOKEN
docker compose --env-file .env up -d --build --wait
```

The dashboard is then at `http://127.0.0.1:8811` and the API at `http://127.0.0.1:8810`. CI uploads runs and fetches the main baseline:

```bash
gauge ci --server https://your-gauge-host --token "$GAUGE_TOKEN"
# the baseline is the newest main run that did not fail its gate; to accept a new, lower level on purpose, from main:
gauge run --server https://your-gauge-host --token "$GAUGE_TOKEN"
```

`POST /api/runs` needs the bearer token. Reads need it too, or the optional read-only `GAUGE_READ_TOKEN`, unless you set `GAUGE_PUBLIC_READ=1`: stored runs hold full prompts and outputs. (The Streamlit dashboard reads the database directly; put it behind your own auth if the data is private.)

## Deploy on a new server

### Quick steps

Do these in order on the server. ✅ = tested on an empty Docker machine. ⚠️ = not tested on one.

1. Finish steps 1 to 8 of the [homelab guide](https://github.com/devhamza246/homelab#set-up-a-new-server) (private repository). ⚠️
2. Download the code. ✅
   ```bash
   git clone https://github.com/devhamza246/gauge.git /mnt/Data/Github/gauge
   ```
3. Go to its folder. ✅
   ```bash
   cd /mnt/Data/Github/gauge
   ```
4. Create the settings file. This makes both required secrets for you. Run it only once: a second run replaces the database password. ✅
   ```bash
   (umask 077; printf 'POSTGRES_PASSWORD=%s\nGAUGE_TOKEN=%s\n' "$(openssl rand -hex 24)" "$(openssl rand -hex 32)" > .env)
   ```
   Moving from an old server? Skip this command. Copy the old `.env` here, then [copy the old data](#4-database-and-data).
5. Go to the homelab folder. ✅
   ```bash
   cd /mnt/Data/Github/homelab
   ```
6. Start Gauge. Wait for the line `Deployed gauge ...`. ✅
   ```bash
   ./scripts/pull-deploy-gauge.sh /mnt/Data/Github/gauge
   ```

**Check that it works:**

1. Run this on the server. It must print `{"status":"ok"}`. ✅
   ```bash
   curl -sS http://127.0.0.1:8810/healthz
   ```
2. Open <https://gauge.hamzacodes.dev>. A new server shows "No runs yet". ⚠️

| Fill in | Required? | Where to get it |
|---|---|---|
| `POSTGRES_PASSWORD` | yes | Step 4 makes it |
| `GAUGE_TOKEN` | yes | Step 4 makes it. Give the same value to projects that upload their runs here |
| `ANTHROPIC_API_KEY` | no | [platform.claude.com](https://platform.claude.com/settings/keys). Only for the [daily paid run](#3-settings) |

Something failed, or you need more? The details are below, with the same marks. The ✅ steps were run on 2026-12-25 or later with made-up secrets.
"homelab" means the private repository from step 1.

### 1. Before you start ⚠️

- Homelab steps 1 to 8 are done: Docker, the login to `ghcr.io`, the shared network `ingress_default`, nginx and the Cloudflare tunnel.
- The tunnel has a route for `gauge.hamzacodes.dev` (homelab step 8). The nginx file for it is already in homelab.
- Gauge needs no other app.
- Optional: an Anthropic API key from [platform.claude.com](https://platform.claude.com/settings/keys), only for the daily run on a real model and the free
  "Run it yourself" allowance. It costs money, limited to $0.01 per day by default.

### 2. Get the code ✅

```bash
git clone https://github.com/devhamza246/gauge.git /mnt/Data/Github/gauge
cd /mnt/Data/Github/gauge
```

Keep this path: homelab's `projects/gauge.conf` points to it. Do not edit files here, because a deploy refuses a checkout with local changes (`.env` is ignored by Git and is fine).

### 3. Settings

Tested ✅.

**Moving from an old server?** Copy its `.env` instead (then `chmod 600 .env`): the database password must match the data. Otherwise this writes a new one with random secrets:

```bash
(umask 077; cat > .env <<S
POSTGRES_PASSWORD=$(openssl rand -hex 24)
GAUGE_TOKEN=$(openssl rand -hex 32)
S
)
```

To switch on the daily run, open `.env` in an editor and add `COMPOSE_PROFILES=live` and `ANTHROPIC_API_KEY=` followed by the key.

Required settings:

| Setting | What it is |
|---|---|
| `POSTGRES_PASSWORD` | Database password. Letters and digits only, because it becomes part of a URL. Used when the database is first created; [changing it later](#7-later-deploys-and-changes) takes one more step |
| `GAUGE_TOKEN` | Token that uploads runs, and reads them. Projects that upload to this server need the same value |

Optional settings. Leave them out unless you need them:

| Setting | Without it | What it is |
|---|---|---|
| `COMPOSE_PROFILES` | no daily run | `live` starts the daily run (`gauge-live-eval`). It needs `ANTHROPIC_API_KEY`; without it every run fails and nothing is uploaded |
| `ANTHROPIC_API_KEY` | visitors can only use their own key | Used by the daily run and the free "Run it yourself" allowance |
| `GAUGE_LIVE_DAILY_CAP_USD` | `0.01` | Most that both may spend together per UTC day, in USD |
| `GAUGE_LIVE_RUNS_PER_VISITOR` | `2` | Free runs per visitor per day |
| `GAUGE_LIVE_AT` | `05:17` | Time of the daily run, in UTC |
| `GAUGE_READ_TOKEN` | no second token | Second token that can read runs but not upload. Make it with `openssl rand -hex 32` |
| `GAUGE_PUBLIC_READ` | `0` | `1` lets anyone read runs through the API, with full prompts and outputs |
| `GAUGE_API_PORT`, `GAUGE_UI_PORT` | `8810` and `8811` | Ports on the server itself (127.0.0.1). nginx does not use them |
| `POSTGRES_DATA_DIR` | Docker volume | Full path of the folder for the database files, for a faster disk. Stop the app and copy the files there first, otherwise it starts with an empty database |

Leave `GAUGE_IMAGE_TAG` out: the deploy script sets it. The compose file sets `GAUGE_DB`, `GAUGE_SERVER`, `GAUGE_LIVE_LEDGER` and `GAUGE_LIVE_STATE` itself.

### 4. Database and data

Tested ✅.

| Volume | Holds | On a new server |
|---|---|---|
| `gauge_pgdata` | PostgreSQL 16: all runs with their traces | Created empty. The tables create and upgrade themselves when the API or dashboard starts |
| `gauge_live-data` | Today's spend, visitor counts, runs waiting to be uploaded | Created empty |

An empty server works, but past runs, including the imported Docsift and Stacklight results, exist only in the old `gauge_pgdata`. To keep them, copy both
volumes **before step 5**: run `docker compose --env-file .env --profile live stop` in the old checkout, then use the volume commands in homelab, "Bring data from the old server".

### 5. First deploy ✅

From the homelab folder:

```bash
cd /mnt/Data/Github/homelab
./scripts/pull-deploy-gauge.sh /mnt/Data/Github/gauge
```

It takes the newest commit on `main`, downloads the image that CI built and scanned for it, starts everything and waits until it is healthy. The last line is
`Deployed gauge <commit>`. If the image cannot be downloaded it builds one on the server instead, which takes longer ⚠️.

With the live profile on, the first paid run starts right away, not at `GAUGE_LIVE_AT`. This was tested without a real key, so the paid run and its upload are ⚠️.

### 6. Check

```bash
./scripts/status.sh gauge                       # postgres, api and dashboard are healthy
curl -sS http://127.0.0.1:8810/healthz          # {"status":"ok"}; this also asks the database
curl -sS http://127.0.0.1:8811/_stcore/health   # ok
```

The three commands above are ✅. These two need the real domain and a real key ⚠️:

```bash
curl -sS https://gauge.hamzacodes.dev/healthz   # {"status":"ok"} through Cloudflare and nginx
docker logs --tail 5 gauge-live-eval            # only with the live profile: "uploaded run ..." and "next live run at ..."
```

Open <https://gauge.hamzacodes.dev>. On an empty server it says "No runs yet". To fill it with a free sample run on the simulated model ✅:

```bash
docker exec -e GITHUB_REF_NAME=main gauge-api \
  gauge run -c /app/examples/support_bot/gauge.yml --server http://127.0.0.1:8000 --allow-failures
```

If you made a new `GAUGE_TOKEN`, update it wherever a project uploads to this server.

### 7. Later deploys and changes

Gauge does not deploy itself after a merge: the repository is public, so it has no runner on the server. Once CI on `main` is green, repeat step 5 ✅.
Run it again after a change to `.env` too; a plain `docker compose up` would look for an image called `local` and build it.

If Claude refuses the server's key, the credit runs out or the model is retired, Gauge writes a `HOMELAB_ALERT` line to its log and homelab posts it to Slack
(`#homelab-alerts`). To put in a new key, change `ANTHROPIC_API_KEY` in `.env` and repeat step 5. Visitors' own keys are never reported.

To change the database password, set it in the running database first, then put the same value in `.env` and repeat step 5 ✅:

```bash
docker exec -it gauge-postgres psql -U gauge -c '\password gauge'
```

### 8. Rollback ✅

Give the script the full 40-character SHA of an older commit on `main` (`git -C /mnt/Data/Github/gauge log --format='%H %s' -10`):

```bash
cd /mnt/Data/Github/homelab
./scripts/pull-deploy-gauge.sh /mnt/Data/Github/gauge <FULL_COMMIT_SHA>
```

- The database is **not** rolled back. Migrations only add to it, so the previous version keeps working on the newer database.
- Commits before 2026-12-20 (`ac3e06a`) have no image in the registry.
- Commits before `480dd2d` do not start without an Anthropic key. If you have none, add `ANTHROPIC_API_KEY=unused` to `.env` for the rollback and remove it when you return to a newer version.
- `GAUGE_IMAGE_MODE=build` in front of the command builds on the server instead of downloading ⚠️.
- To stop Gauge and keep its data: `docker compose --env-file .env --profile live down` in its folder. Never add `-v`: that deletes the runs.

## What is and is not proven here

Honest status, so you can weigh the claims:

- **Tested:** the test suite, run on Linux and Windows in CI (storage also on PostgreSQL), covers the scorers, judge cassettes, runner and timeouts, tracing (streamed and async), the spend cap and the run-it-yourself panel, regression logic, storage, API auth and the CLI,
  including a degrade-the-prompt run that must fail the gate.
- **The CI example uses a simulated model.** `examples/support_bot` runs a deterministic keyword "LLM" so the CI gate
  and the failing-PR demo are free and reproducible.
- **A real model runs daily.** `examples/support_live` sends the same prompt and the 20 distinct tickets to
  `claude-haiku-5-5` (structured JSON output, low effort, thinking off) once a day on the server, under a
  $0.01/day cap, and uploads the run to the dashboard. First run (2026-12-12): **15/20 (75%)**, category right on
  20/20, all 5 misses on priority; 20 calls cost **$0.00097**, p50 0.9 s, p95 3.9 s, 8 s for the suite at concurrency 4.
  Read the score with the labels in mind: they were written for the simulator, and in at least two misses (t002, an
  invoice-download question, and t004, money taken for a failed payment) the model follows the prompt's own rules
  better than the label does. They are kept as they are, not relabelled to raise the score. Reproduce with
  `pip install ".[live]"` and `python examples/support_live/run_daily.py --once` (needs `ANTHROPIC_API_KEY`).
- **Real data:** results from the Docsift (40 documents) and Stacklight (53 questions) eval harnesses are imported into
  the hosted dashboard with `gauge import`. They are those projects' own numbers, not re-measured by Gauge.
- **Judge calibration: 19 of 20 (95%) agreement with human labels** for the `rag_faithfulness` scorer with `claude-haiku-5-5`
  (target at least 90%; [`REPORT.md`](examples/calibration/REPORT.md), recorded replies in `judge.cassette.jsonl`, re-checkable offline with
  `gauge calibrate --judge-mode replay`). Read it narrowly: the 20 labels are short, clear-cut cases I wrote by hand (10 faithful,
  10 not), and the one disagreement (c13) is arguable. It shows the judge handles easy cases, not that it is accurate on your data;
  calibrate again on labels from your own domain. Reproduce with `ANTHROPIC_API_KEY=... bash scripts/calibrate.sh`.
- **Out of scope for v0.1:** hosted SaaS, human annotation UI, distributed tracing, alerting, prompt versioning,
  support for every provider (Anthropic and OpenAI-compatible judges; Anthropic and OpenAI client wrappers).

## Development

```bash
pip install -e ".[server,dev]"
pytest
```

MIT licensed.

---

More on how Gauge was designed and what it does: [Gauge project write-up on hamzacodes.dev](https://hamzacodes.dev/projects/gauge).

Built by Hamza Hameed, Python backend & AI engineer in Lahore - [hamzacodes.dev](https://hamzacodes.dev)
