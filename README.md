# generative-ui-agent-demo

A small, dependency-free implementation of **Generative UI**: an agent that
answers with *components*, not just text. A weather question comes back as
a weather card, a money transfer pauses on a real confirmation dialog until
you click, a long report shows a live progress bar and then a table and a
chart — all streamed over a bidirectional event protocol, in three
selectable flavors (static, declarative, open-ended).

## Why

Most AI apps are still a chat thread: the user types, text comes back.
That was fine for Q&A, but agents now run workflows, call tools, hold
state and wait for human approval, and chat was not built for any of that.
Products that feel different let the agent participate in the *interface*:
a weather tool returns a weather card, a sensitive action renders a dialog
and waits.

Generative UI is not an LLM writing raw HTML, not fancier Markdown, and not
replacing the frontend with a model. Developers pre-build components for
the interactions agents keep needing (progress indicators, dialogs, data
tables, charts); at run time the agent picks one and fills in the data; the
frontend already knows how to render it. Three flavors are emerging:

| Flavor | The agent sends | Control vs. flexibility |
|---|---|---|
| **static** | one registered component + props | maximum control and consistency |
| **declarative** | a small layout tree assembled from registry primitives | flexible but predictable — only registered nodes exist |
| **open-ended** | raw HTML (rendered in a sandboxed iframe) | maximum flexibility, little control |

Components alone are not enough, though: the agent must push updates out
and receive decisions back in real time. That is the job of the event
protocol in `backend/events.py`, whose event names follow
[AG-UI](https://github.com/ag-ui-protocol/ag-ui) (lifecycle, text, tool
calls, state) with `CUSTOM` events for the UI payloads. The three layers —
*what* to render (registry), *how* to sync (events), and *how it looks*
(the frontend) — stay separate, so the agent framework can change without
touching the UI and components can change without rewriting agent logic.
For a production React stack that implements this split with the AG-UI,
A2UI and MCP Apps specs, see [CopilotKit](https://github.com/CopilotKit/CopilotKit)
and [A2UI](https://github.com/google/A2UI); this repo is a from-scratch
illustration of the same ideas.

## How it works

```mermaid
sequenceDiagram
    participant U as User (browser)
    participant F as Frontend<br/>static/index.html<br/>component renderers
    participant S as Server<br/>backend/server.py
    participant A as Agent<br/>backend/agent.py
    participant T as Tools<br/>backend/tools.py

    U->>F: "transfer $250 to Alice"
    F->>S: POST /run {message, flavor}
    S->>A: run()
    A-->>F: RUN_STARTED, STATE_SNAPSHOT (SSE)
    A-->>F: TEXT_MESSAGE_* "needs your approval"
    A-->>F: CUSTOM ui.render ConfirmationDialog (slot "dialog")
    A-->>F: CUSTOM ui.await_decision {dialog_id}
    Note over A: blocked on DecisionBus.wait()
    U->>F: clicks Approve
    F->>S: POST /decision {dialog_id, approve}
    S->>A: DecisionBus.submit()
    A->>T: execute_transfer()
    A-->>F: TOOL_CALL_START/ARGS/END/RESULT
    A-->>F: STATE_DELTA, CUSTOM ui.render Receipt (slot "main")
    A-->>F: RUN_FINISHED
```

- **Registry** (`backend/registry.py`): six components (`WeatherCard`,
  `ConfirmationDialog`, `ProgressIndicator`, `DataTable`, `BarChart`,
  `Receipt`) with small prop schemas, six layout primitives (`Card`, `Row`,
  `Heading`, `Text`, `Metric`, `List`) and validators for all three flavors.
  Every `ui.render` payload is validated *before* it is streamed; anything
  off-registry is an error, never a render.
- **Events** (`backend/events.py`): `RUN_*`, `STEP_*`, `TEXT_MESSAGE_*`,
  `TOOL_CALL_*`, `STATE_SNAPSHOT`/`STATE_DELTA` (JSON-Patch style) and
  `CUSTOM` with `ui.render`, `ui.update`, `ui.await_decision`. Encoded as
  Server-Sent Events. `DecisionBus` carries dialog answers back to the run
  that is waiting for them.
- **Agent** (`backend/agent.py`): scripted intents — *weather in X*,
  *transfer $N to Y*, *sales report for Z* — that stream text, call the
  deterministic tools, and render the result in the requested flavor. The
  confirmation dialog is always a registered component regardless of
  flavor: an approval step must be a controlled element the app owns.
- **Planner** (`backend/planner.py`, optional): the same decision made by
  an LLM. The registry description goes into the prompt, the model answers
  with JSON naming a component (or a layout), and the answer is validated
  against the registry before use.
- **Frontend** (`static/index.html`): vanilla JS, no build step. Renderers
  for every registry entry, a slot-based surface (`main`, `dialog`,
  `progress`), a JSON-Patch state panel, an event log, and the decision
  round-trip. Open-ended HTML goes into `<iframe sandbox="">`.

## Quick start

```bash
git clone <this repo> && cd generative-ui-agent-demo
python -m unittest discover -s tests -t .     # 20 offline tests, < 1 s
python -m backend.server --port 8090          # then open http://127.0.0.1:8090
```

Requires Python 3.9+. No third-party packages.

In the page, pick a flavor and try:

- `weather in Lisbon` — tool call, then a weather card (static), a
  Card/Metric/List layout (declarative) or raw HTML in a sandboxed iframe
  (open-ended).
- `transfer $250 to Alice` — the run pauses on a confirmation dialog;
  Approve executes the transfer and renders a receipt, Cancel ends the run
  with nothing sent, no answer within `--decision-timeout` seconds cancels.
- `sales report for EMEA` — a progress bar updated through `ui.update` and
  `STATE_DELTA` events, then a table (static) or chart + table (declarative).

Talk to the backend without the page:

```bash
curl -N -s localhost:8090/run -H 'Content-Type: application/json' \
  -d '{"message":"weather in Oslo","flavor":"declarative"}'
# data: {"type": "RUN_STARTED", ...}
# data: {"type": "CUSTOM", "name": "ui.render", "value": {"slot": "main", "flavor": "declarative", "layout": {...}}}

curl -s localhost:8090/decision -H 'Content-Type: application/json' \
  -d '{"dialog_id":"dlg_…","decision":"approve"}'
```

### Letting a model choose the component

```bash
export GENUI_API_KEY=...                    # any OpenAI-compatible endpoint; GENUI_BASE_URL / GENUI_MODEL optional
python -m backend.planner "weather in Oslo" --flavor declarative
```

`LLMPlanner.plan()` returns `{"render": {...}, "text": "..."}` only if the
model's JSON validates against the registry; swap it into `Agent` where the
scripted `_weather_render` / `_report_render` methods choose components.

## Code map

```
generative-ui-agent-demo/
├── backend/
│   ├── registry.py     COMPONENTS + PRIMITIVES with prop schemas; validate_component / validate_layout /
│   │                   validate_html / validate_render; describe_for_prompt() for the planner
│   ├── events.py       AG-UI-style event constants, Event + SSE encoding, DecisionBus (dialog answers)
│   ├── tools.py        deterministic get_weather / execute_transfer / build_sales_report (+ parse_transfer)
│   ├── agent.py        Agent.run(): intents → text, tool calls, ui.render / ui.update, await_decision, state deltas
│   ├── planner.py      optional LLMPlanner + parse_plan() (registry-validated model output)
│   └── server.py       stdlib HTTP server: GET / (frontend), /registry, /healthz; POST /run (SSE), /decision
├── static/index.html   the frontend: renderers per registry entry, declarative layout renderer,
│                       sandboxed iframe for open-ended html, SSE reader, state patching, decision POST
├── tests/test_demo.py  registry validation, event sequences per flavor, approve/reject/timeout flows,
│                       planner parsing, HTTP streaming and the decision round-trip
├── requirements.txt    intentionally empty — standard library only
└── .gitignore
```

## Notes and limits

- The human-in-the-loop step keeps the run's SSE stream open while it
  waits. AG-UI implementations usually end the run at the tool call and
  start a new run with the user's answer; the bus-based approach here is
  simpler to read and enough for a single-process demo.
- `STATE_DELTA` uses `add` / `replace` / `remove` on JSON-pointer paths; the
  frontend applies them in place, so the state panel always mirrors the
  agent's view.
- Open-ended HTML is size-checked and rejected if it contains scripts or
  inline event handlers, then rendered with `sandbox=""` (no scripts, no
  same-origin access). That is the minimum; the flavor is inherently the
  least controllable, which is the point of showing it next to the others.
