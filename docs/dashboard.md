# AnchorPrune dashboard

Use the read-only dashboard to inspect a run saved by the local FastAPI service. For each run, you can see:

- which anchors were kept (system / domain / runtime)
- which payloads were quarantined and why
- what was compressed / evicted / kept active
- which reasoning milestones were retained
- how the context grew over steps
- which audit events occurred

## Pages

- **`/`** — project positioning and live API health (status dot + version).
- **`/runs`** — table of persisted runs (id, goal, domain, status, created /
  updated) with a link into each run.
- **`/runs/[runId]`** — the run microscope: summary cards plus tabs.

### Run detail tabs

| Tab            | Shows                                                           |
| -------------- | --------------------------------------------------------------- |
| **Graph**      | Grouped governed-state graph (anchors → milestones → payload)   |
| **Anchors**    | Class/type/priority/weight/status; inactive anchors stay listed |
| **Payloads**   | Block type, pruning state, utility, tokens + state/flag filters |
| **Quarantine** | Quarantined blocks, the statement that conflicted, its category |
| **Milestones** | Reasoning checkpoints; withdrawn ones carry the reason          |
| **Audit**      | Expandable event timeline (raw JSON per event)                  |
| **Metrics**    | Context growth, token usage, state counts, pruning breakdown    |

## State graph

The state graph uses three columns. [React Flow](https://reactflow.dev)

- **Column 1 — anchors**, ordered system → domain → runtime, color-coded.
- **Column 2 — milestones**, linked back to anchors and source blocks.
- **Column 3 — payload blocks**, colored by pruning state; evicted hidden by
  default.

Edges are drawn only where the state graph declares them (payload→anchor,
milestone→anchor, milestone→source block, and conflict edges whose endpoints
resolve to real nodes). The UI never infers linkage.

## Panels

Each panel is a pure view over one slice of the `GET /runs/{id}/state`,
`/audit`, or `/metrics` response. The **Quarantine** panel shows
payloads the Anchor Governor blocked from the decision context, and the conflict
edges (including critical hard gates) with the rule behind each one.

## Metrics

Charts are built with [Recharts](https://recharts.org) from
`GET /runs/{id}/metrics` and the final state snapshot:

- **Context growth** — composed input tokens per step.
- **Token usage** — input vs output tokens per step.
- **State object counts** — anchors / payload / quarantined over steps.
- **Payload by state** — final-snapshot pruning breakdown (active / compressed /
  quarantined / evicted). The read-only API exposes pruning _state_ per block,
  not a per-step action log, so this is a snapshot breakdown.

> Charts become more informative on long-running runs. A two-step run looks
> flat by design; seed a 6–10 step run to see context growth, retention, and
> pruning trends develop.

## Local development

From the repository root, activate the Python environment and start the API.

```bash
pip install -e ".[api]"
anchorprune serve --db .anchorprune/anchorprune.db
```

In a second terminal at the repository root, create a sample run through the API, then start the dashboard.

```bash
python3 scripts/demo_run.py
cd dashboard
npm ci
npm run dev -- --hostname 127.0.0.1
```

Open the run URL printed by the script. The CLI's `anchorprune run` command saves local JSON files, while the dashboard lists runs in the API's SQLite database. [Demo walkthrough](demo.md)

To point the dashboard at a different API, set this in `dashboard/.env.local` before starting or building the dashboard.

```bash
NEXT_PUBLIC_ANCHORPRUNE_API_URL=http://127.0.0.1:8000
```

Stop `npm run dev` before you run `npm run build`. Both write to `dashboard/.next`,
and building while the dev server runs makes its pages fail with a missing-module
error. If that happens, stop the dev server, delete `dashboard/.next`, and start it
again.

Verification:

```bash
npm run typecheck
npm run build
npm run lint
```

## Run with Docker Compose

With ports 3000 and 8000 available, start both services from the repository root.

```bash
docker compose up --build -d
```

Once the [health endpoint](http://127.0.0.1:8000/health) reports `ok`, run
`python3 scripts/demo_run.py` on the host. Open the dashboard URL it prints.
Compose publishes both ports on loopback and keeps SQLite in its named
`anchorprune_data` volume. Use `docker compose down` to stop the stack and
retain the demo runs for another session.

## Limitations

- **Read-only** — no mutation of governed state from the UI.
- **No auth, no RBAC, no multi-tenancy** — local-first only.
- **Not a SaaS product** — no billing, user management, or cloud deployment.
- The composed prompt is produced server-side and is not exposed by the
  dashboard API. The terminal integration example prints the composed prompt.
