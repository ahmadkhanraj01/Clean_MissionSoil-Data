# Deploy: the weekly run on a server

```
laptop: git pushall → GitHub `main` → static → unit → db tests → tests passed → CodeCommit `Ahmad`
server, Sunday 01:00 (cron) → run_weekly.sh → update from CodeCommit `Ahmad` → preflight → live run, steps 1–45
```

The server only makes outgoing connections, so it works behind a firewall. Steps 46–47 (publish to `metadata`) are never run by cron.

**Status (2026-12-23):** installed on the server without cron; a dry run of steps 44–45 passed there. The full dry run and the first live run are still to do.

Contents: [CI/CD](#cicd) · [What one run does](#what-one-run-does) · [When a run failed](#when-a-run-failed) · [Choose the database](#choose-the-database) · [Set up the server](#set-up-the-server) · [Settings](#settings) · [Common problems](#common-problems) · [After a good run](#after-a-good-run) · [Roll back](#roll-back-the-code)

| File | What |
|---|---|
| `run_weekly.sh` | what cron calls: lock, update, dependencies, preflight, pipeline, deletes run logs older than 90 days (`PIPELINE_LOG_DAYS`) |
| `push_all.sh` | `git pushall`, on the development machine: GitHub, wait for the tests, then CodeCommit |
| `preflight.py` | checks libraries, `.env`, database, Chromium, Mistral key and disk before step 1, and names every problem with its fix |
| `crontab.example` | the cron line |

## CI/CD

| Workflow (`.github/workflows/`) | When | What |
|---|---|---|
| `pr.yml` | pull request, push to `main` | `static` → `unit` → `db`, each only if the one before passed; on `main` then `promote` |
| `pr.yml`, job `promote` | push to `main`, all tests green | moves GitHub's branch `production` to that commit. `git pushall` waits for this before it pushes to CodeCommit, so a red test means the server keeps the previous version |
| `nightly.yml` | every night 02:00 UTC | checks the live APIs (Solr, Crossref, DataCite, OpenAIRE), opens an issue on failure |
| `release.yml` | tag `v*` | all layers, then publishes `pipeline_dfd.html` |

GitHub only runs the tests; the server gets its code from CodeCommit alone. Set up `git pushall` once per clone (remotes `origin` = GitHub, `codecommit` = CodeCommit): `git config alias.pushall '!deploy/push_all.sh'`. If it stops or times out (15 minutes), run it again. Do not push to `Ahmad` directly: that skips the tests.

CI never gets database credentials; the pipeline itself runs only on the server.

**First push:** GitHub may refuse `promote` because the commit changes workflow files. Then create a deploy key **with** write access, store its private half as the repository secret `PROMOTE_KEY`, and add `ssh-key: ${{ secrets.PROMOTE_KEY }}` next to `fetch-depth: 0` in that job.

## What one run does

1. **Lock.** If another run is still going, this one is skipped (and says so in its log).
2. **Update.** Fetches `Ahmad` from CodeCommit and checks it out. Files the steps rewrite (SoilVoc outputs, the URL report) are reset; ignored files (`.env`, `data/`, logs) stay. `requirements.txt` is installed only when it changed. If CodeCommit cannot be reached, the run stops.
3. **Preflight.** Any problem stops the run before a step has written anything.
4. **Pipeline.** Steps 1–45, live. The first failed step stops the run; the later ones are `NOT RUN`.
5. **Clean up.** Deletes `run_*`, `report_*`, `cron_*` and `steps_*` older than 90 days.

| Command | What |
|---|---|
| `deploy/run_weekly.sh` | the full run above |
| `deploy/run_weekly.sh --from-step N` | resume at step N: live, no update |
| `deploy/run_weekly.sh --dry-run` | steps 1–45 as a dry run: read-only session, steps without a dry run are skipped, goes on after a failure |

| Exit code | Meaning |
|---|---|
| 0 | everything ran (possibly with warnings, see the report) |
| 1 | a step or the preflight failed, or the run was skipped because of the lock |
| 2 | wrong option |

Cron gets one line on stderr when a run fails, and nothing when it succeeds. With `MAILTO` in the crontab and a working mail server, that line arrives by mail.

## When a run failed

1. Read **`Pipeline/logs/LAST_FAILURE.txt`**. It says which step, why (`REASON`), the first error before it (`EARLIER`), the command, the traceback and the last 50 lines. The file is not removed by a later good run, so check its date.
2. Fix the cause.
3. Run the `RESUME` line from that file, e.g. `deploy/run_weekly.sh --from-step 17`. A resume does not update the code, because later steps read files the earlier steps wrote.

| File in `Pipeline/logs/` | What |
|---|---|
| `LAST_FAILURE.txt` | the newest failure |
| `cron_<time>.log` | everything one cron run printed, also when it failed before step 1 |
| `report_<time>_live.md` | one line per step, failures, warnings, resume command |
| `steps_<time>_live/stepNN_<script>.log` | full output of one step |
| `steps_<time>_live/stepNN_<script>.ERROR.txt` | why that step failed |

A failure file looks like this:

```
STEP     4  harvest_cordis_project_metadata.py  (harvest)
RESULT   FAILED (exit 1) after 1.9s, 2026-12-17 11:19:17
REASON   psycopg2.errors.UndefinedTable: relation "harvest.sources" does not exist
COMMAND  /opt/.../.venv/bin/python /opt/.../harvest_cordis_project_metadata.py
RESUME   /opt/.../deploy/run_weekly.sh --from-step 4
FULL LOG Pipeline/logs/steps_20261217_111915_live/step04_harvest_cordis_project_metadata.log

TRACEBACK
...
LAST 50 LINES
...
```

While `validate` is only half processed after a stop, `metadata` (the published data) is untouched. Do not publish until the run has finished.

To watch a run: `.venv/bin/python Pipeline/progress_ui.py`, then open port 8765 through an SSH tunnel (`ssh -L 8765:localhost:8765 <server>`).

`OK (n warnings)` means the step finished but some items failed (one web page, one record). It does not stop the run; the report lists them.

Step 38 stops the run on purpose when the text-cleanup diff needs a person. Review it, then `deploy/run_weekly.sh --from-step 39`.

## Choose the database

| | `msp-kh-dev` | `msp-kh-stage` |
|---|---|---|
| Earlier live runs | yes, December 2026 | not as a full run |
| Step 4 (CORDIS) | works | **fails:** `harvest.sources` does not exist |
| Step 7 (Solr) | works | **fails:** `harvest.items.updated_date` does not exist |
| `MSP_ALLOW_NON_STAGE` | must be `1` (steps 27, 28, 31) | not needed |

The two stage problems were last checked in the notes of `Harvesting/CORDIS/README.md` and `Harvesting/Solar_API/README.md`, which also say how to fix them. `python Pipeline/verify_readonly.py` checks a database again without writing. Step 41 runs `ALTER TABLE`, so the database user must own `validate.records`.

## Set up the server

Ubuntu/Debian, Python 3.11 like CI, as a normal user (not root). The user needs read access to CodeCommit over SSH: an IAM SSH key, with its key ID as `User` in `~/.ssh/config`.

```bash
sudo apt-get install -y git util-linux postgresql-client python3-venv libgeos-dev libproj-dev libgdal-dev
git clone -b Ahmad ssh://git-codecommit.eu-west-1.amazonaws.com/v1/repos/MissionSoil-Data Clean_MissionSoil-Data && cd Clean_MissionSoil-Data
git checkout --detach origin/Ahmad                    # the update refuses to run on a branch
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/playwright install --with-deps chromium     # asks for sudo: system libraries
cp .env.template .env && chmod 600 .env               # fill in, see below
```

In `.env`: the `DB_*1` settings, `MISTRAL_API_KEY`, and
- `PIPELINE_DB`: the database this job may write to. It must equal `DB_NAME1`, so a wrong `.env` cannot write to the wrong database.
- `PIPELINE_AUTO_UPDATE=1`: **servers only.** Each run then discards local edits to tracked files. Never set it on a development machine.
- `MSP_ALLOW_NON_STAGE=1` when the database is not `msp-kh-stage`.

Copy the caches in `data/` from the machine that ran the pipeline so far (`*_cache.json`, `landclass/`), so answered lookups and paid Mistral scores are reused. Then:

```bash
deploy/run_weekly.sh --dry-run     # writes nothing to the database
deploy/run_weekly.sh               # first live run, supervised (tmux): step 45 can take about 12 h the first time
crontab -e                         # then add the line from crontab.example
```

Test the dry run once from cron too: its environment is smaller than a login shell's.

## Settings

In `.env` (an environment variable of the same name wins):

| Name | Needed | Meaning |
|---|---|---|
| `DB_HOST1`, `DB_PORT1`, `DB_NAME1`, `DB_USER1`, `DB_PASSWORD1`, `DB_SCHEMA1` | yes | the database |
| `PIPELINE_DB` | yes | name of the database this job may write to; must equal `DB_NAME1` |
| `PIPELINE_AUTO_UPDATE` | servers: `1` | update the code before each run; refuses to work on a branch |
| `MISTRAL_API_KEY` | yes | step 45; record titles and abstracts are sent to Mistral |
| `MSP_ALLOW_NON_STAGE` | not on stage: `1` | lets steps 27, 28 and 31 write there |
| `PIPELINE_PYTHON` | no | Python to use instead of `.venv/bin/python` |

`PIPELINE_LOG_DAYS` (default 90) is read from the environment only: set it in the crontab.

**Other schedule:** change the first five fields of the cron line, e.g. `0 1 1 * *` for the 1st of each month.

## Common problems

| `REASON` says | Do |
|---|---|
| `preflight: ...` | each problem is named with its fix |
| `could not fetch 'Ahmad' from CodeCommit` | `git fetch origin` as the same user; check the SSH key and the network |
| `... this checkout is on a branch` | `git checkout --detach origin/Ahmad`. Save local edits first |
| `Solr answered HTTP 5xx twice` | the source was down: resume with `--from-step 7` |
| `catalogue download failed` / `the catalogue stopped after ...` (17) | the catalogue was down or incomplete; the old file was kept. Resume with `--from-step 17` |
| `n batch(es) failed` (11) | the batch, source and database error are in the message; the other batches are done |
| `Error: no ... scraped` or `no ... stored` (1, 2, 4, 5) | the site is down, blocks the server or changed its pages; see the step log |
| `The EU CAP search returns the same projects` (6) | the portal's search is broken; see `Harvesting/EUCAP/README.md` |
| `RESULT: NEEDS REVIEW` (38) | review the diff, then `--from-step 39` |
| `ROLLED BACK: a column other than url changed` (41) | something else wrote to `validate` at the same time; resume with `--from-step 41` |
| `killed by SIGKILL` | usually out of memory: `journalctl -k \| grep -i oom` |
| `stopped after ...s` | time limit of the step (`STEP_TIMEOUTS` in `Pipeline/run_pipeline.py`) |
| no `cron_*.log` at all | cron did not start it: `systemctl status cron`, `grep CRON /var/log/syslog` |

## After a good run

- **Publish** (by hand, asks for the database name): `.venv/bin/python Pipeline/run_pipeline.py --run --live --only 46 47`
- Steps 10–12 rewrite titles and abstracts from the harvest, so a manual `apply_cleanup.py` is undone by every weekly run. Reapply it before publishing.
- Live runs leave backup tables in `validate`, and publishing leaves `metadata_backup_*` schemas. Nothing deletes them automatically:
  ```sql
  SELECT table_schema, table_name, pg_size_pretty(pg_total_relation_size(format('%I.%I', table_schema, table_name)::regclass))
  FROM information_schema.tables WHERE table_name LIKE '%backup%' OR table_schema LIKE 'metadata\_backup\_%' ORDER BY 1, 2;
  ```

## Roll back the code

`git revert <bad commit>`, then `git pushall`. The next run uses it.
