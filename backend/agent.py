"""A scripted agent that participates in the interface, not just the conversation.

``run()`` is a generator of :class:`Event` objects. For a user message it:

1. streams a short text reply (``TEXT_MESSAGE_*``),
2. calls a tool (``TOOL_CALL_*``) and, instead of describing the result in
   prose, renders a registered component with the data (``ui.render``),
3. for sensitive actions renders a ``ConfirmationDialog`` and *pauses*
   (``ui.await_decision``) until the frontend posts a decision,
4. for long tasks renders a ``ProgressIndicator`` and pushes ``ui.update`` /
   ``STATE_DELTA`` events while the work runs.

The same scenario can be rendered in any of the three flavors; only the
``ui.render`` payload changes (component+props, layout tree, or raw html).
The confirmation dialog is always a registered component: an approval
step must be a controlled element the app owns, whatever the flavor.

The agent is scripted (keyword intents + deterministic tools) so the demo
runs offline; ``planner.LLMPlanner`` can replace the component choice with
a model call.
"""

from __future__ import annotations

import html
import time
from typing import Any, Dict, Iterator, List, Optional

from . import tools
from .events import (
    CUSTOM,
    RUN_ERROR,
    RUN_FINISHED,
    RUN_STARTED,
    STATE_DELTA,
    STATE_SNAPSHOT,
    STEP_FINISHED,
    STEP_STARTED,
    TEXT_MESSAGE_CONTENT,
    TEXT_MESSAGE_END,
    TEXT_MESSAGE_START,
    TOOL_CALL_ARGS,
    TOOL_CALL_END,
    TOOL_CALL_RESULT,
    TOOL_CALL_START,
    UI_AWAIT_DECISION,
    UI_RENDER,
    UI_UPDATE,
    DecisionBus,
    Event,
    custom,
    ev,
    new_id,
)
from .registry import FLAVORS, validate_render


class Agent:
    def __init__(self, bus: Optional[DecisionBus] = None, pace_s: float = 0.0, decision_timeout_s: float = 120.0):
        self.bus = bus or DecisionBus()
        self.pace_s = pace_s
        self.decision_timeout_s = decision_timeout_s

    # ------------------------------------------------------------------ helpers
    def _sleep(self, factor: float = 1.0) -> None:
        if self.pace_s:
            time.sleep(self.pace_s * factor)

    def _text(self, text: str) -> Iterator[Event]:
        msg_id = new_id("msg")
        yield ev(TEXT_MESSAGE_START, message_id=msg_id, role="assistant")
        words = text.split(" ")
        for i in range(0, len(words), 3):
            chunk = " ".join(words[i : i + 3]) + (" " if i + 3 < len(words) else "")
            yield ev(TEXT_MESSAGE_CONTENT, message_id=msg_id, delta=chunk)
            self._sleep(0.5)
        yield ev(TEXT_MESSAGE_END, message_id=msg_id)

    def _tool_call(self, name: str, args: Dict[str, Any], fn) -> Iterator[Event]:
        call_id = new_id("call")
        yield ev(TOOL_CALL_START, tool_call_id=call_id, tool_call_name=name)
        yield ev(TOOL_CALL_ARGS, tool_call_id=call_id, delta=args)
        yield ev(TOOL_CALL_END, tool_call_id=call_id)
        self._sleep(4)
        result = fn(**args)
        yield ev(TOOL_CALL_RESULT, tool_call_id=call_id, result=result)
        self._last_result = result

    def _render(self, flavor: str, slot: str, **payload: Any) -> Event:
        validate_render(flavor, payload)
        return custom(UI_RENDER, slot=slot, flavor=flavor, **payload)

    # ---------------------------------------------------------------- scenarios
    def run(self, message: str, flavor: str = "static", run_id: Optional[str] = None) -> Iterator[Event]:
        if flavor not in FLAVORS:
            raise ValueError(f"unknown flavor {flavor!r}")
        run_id = run_id or new_id("run")
        yield ev(RUN_STARTED, run_id=run_id, flavor=flavor)
        yield ev(STATE_SNAPSHOT, snapshot={"run_id": run_id, "tasks": {}, "pending_dialog": None, "last_action": None})
        try:
            lowered = message.lower()
            if "weather" in lowered:
                yield from self._weather(message, flavor)
            elif tools.parse_transfer(message) and any(k in lowered for k in ("transfer", "send", "pay", "wire")):
                yield from self._transfer(message, flavor)
            elif any(k in lowered for k in ("report", "sales", "revenue")):
                yield from self._report(message, flavor)
            else:
                yield from self._text(
                    "I can show live weather (\"weather in Lisbon\"), move money with an approval step "
                    "(\"transfer $250 to Alice\"), or build a sales report with a progress bar (\"sales report for EMEA\")."
                )
            yield ev(RUN_FINISHED, run_id=run_id, outcome="completed")
        except Exception as exc:  # surface failures to the UI instead of dropping the stream
            yield ev(RUN_ERROR, run_id=run_id, message=str(exc))

    # -- weather -------------------------------------------------------------
    def _weather(self, message: str, flavor: str) -> Iterator[Event]:
        city = message.lower().split("weather in", 1)[-1].strip(" ?.!") if "weather in" in message.lower() else "Lisbon"
        city = city.title() or "Lisbon"
        yield ev(STEP_STARTED, step="lookup_weather")
        yield from self._text(f"Checking the weather in {city}.")
        yield from self._tool_call("get_weather", {"city": city}, tools.get_weather)
        data = self._last_result
        yield self._weather_render(flavor, data)
        yield ev(STEP_FINISHED, step="lookup_weather")

    def _weather_render(self, flavor: str, data: Dict[str, Any]) -> Event:
        slot = "main"
        if flavor == "static":
            return self._render(flavor, slot, component="WeatherCard", props=data)
        if flavor == "declarative":
            items = [f"{f['day']}: {f['condition']}, {f['high_c']}/{f['low_c']} °C" for f in data["forecast"]]
            layout = {
                "type": "Card",
                "props": {"title": f"Weather · {data['city']}"},
                "children": [
                    {"type": "Row", "children": [
                        {"type": "Metric", "props": {"label": "Now", "value": f"{data['temp_c']} °C"}},
                        {"type": "Metric", "props": {"label": "Conditions", "value": data["condition"]}},
                    ]},
                    {"type": "Heading", "props": {"text": "Next days"}},
                    {"type": "List", "props": {"items": items}},
                ],
            }
            return self._render(flavor, slot, layout=layout)
        rows = "".join(f"<li>{html.escape(f['day'])}: {html.escape(f['condition'])}, {f['high_c']}/{f['low_c']} °C</li>" for f in data["forecast"])
        markup = (
            f"<div style='font-family:system-ui;padding:12px;border:1px solid #ddd;border-radius:10px'>"
            f"<h3 style='margin:0 0 6px'>{html.escape(data['city'])}</h3>"
            f"<div style='font-size:32px'>{data['temp_c']} °C <small style='font-size:14px'>{html.escape(data['condition'])}</small></div>"
            f"<ul>{rows}</ul></div>"
        )
        return self._render(flavor, slot, html=markup)

    # -- transfer (human in the loop) --------------------------------------------
    def _transfer(self, message: str, flavor: str) -> Iterator[Event]:
        amount, recipient = tools.parse_transfer(message)
        dialog_id = new_id("dlg")
        yield ev(STEP_STARTED, step="confirm_transfer")
        yield from self._text(f"Moving ${amount:,.2f} to {recipient} is a sensitive action, so I need your approval first.")
        yield self._render(
            "static",
            "dialog",
            component="ConfirmationDialog",
            props={
                "dialog_id": dialog_id,
                "title": "Confirm transfer",
                "body": f"Send ${amount:,.2f} to {recipient}? This cannot be undone.",
                "approve_label": "Approve transfer",
                "reject_label": "Cancel",
            },
        )
        yield ev(STATE_DELTA, delta=[{"op": "replace", "path": "/pending_dialog", "value": dialog_id}])
        yield custom(UI_AWAIT_DECISION, dialog_id=dialog_id, timeout_s=self.decision_timeout_s)
        decision = self.bus.wait(dialog_id, self.decision_timeout_s)
        yield ev(STATE_DELTA, delta=[{"op": "replace", "path": "/pending_dialog", "value": None}])
        yield custom(UI_UPDATE, slot="dialog", props={"resolved": True})
        if decision is None:
            yield from self._text(f"No decision within {self.decision_timeout_s:.0f} s, so I cancelled the transfer.")
            yield ev(STEP_FINISHED, step="confirm_transfer", outcome="timeout")
            return
        if decision.get("decision") != "approve":
            yield from self._text("Understood - the transfer was cancelled and nothing was sent.")
            yield ev(STEP_FINISHED, step="confirm_transfer", outcome="rejected")
            return
        yield from self._tool_call("execute_transfer", {"amount": amount, "recipient": recipient}, tools.execute_transfer)
        result = self._last_result
        yield ev(STATE_DELTA, delta=[{"op": "replace", "path": "/last_action", "value": result["reference"]}])
        yield from self._text("Done. Here is the receipt.")
        yield self._receipt_render(flavor, result)
        yield ev(STEP_FINISHED, step="confirm_transfer", outcome="approved")

    def _receipt_render(self, flavor: str, result: Dict[str, Any]) -> Event:
        lines = [
            {"label": "Amount", "value": f"${result['amount']:,.2f}"},
            {"label": "Recipient", "value": result["recipient"]},
            {"label": "Status", "value": result["status"]},
        ]
        if flavor == "static":
            return self._render(flavor, "main", component="Receipt", props={"title": "Transfer receipt", "lines": lines, "reference": result["reference"]})
        if flavor == "declarative":
            layout = {
                "type": "Card",
                "props": {"title": "Transfer receipt"},
                "children": [{"type": "Metric", "props": {"label": l["label"], "value": l["value"]}} for l in lines]
                + [{"type": "Text", "props": {"text": f"Reference {result['reference']}"}}],
            }
            return self._render(flavor, "main", layout=layout)
        rows = "".join(f"<tr><td>{html.escape(l['label'])}</td><td><b>{html.escape(str(l['value']))}</b></td></tr>" for l in lines)
        return self._render(flavor, "main", html=f"<table style='font-family:system-ui'>{rows}<tr><td>Reference</td><td>{html.escape(result['reference'])}</td></tr></table>")

    # -- report (progress + table + chart) ---------------------------------------
    def _report(self, message: str, flavor: str) -> Iterator[Event]:
        region = message.lower().split("for", 1)[-1].strip(" ?.!").upper() if " for " in message.lower() else "ALL"
        task_id = new_id("task")
        yield ev(STEP_STARTED, step="build_report")
        yield from self._text(f"Building the sales report for {region}. This takes a moment.")
        yield self._render("static", "progress", component="ProgressIndicator", props={"task_id": task_id, "label": f"Sales report · {region}", "percent": 0})
        yield ev(STATE_DELTA, delta=[{"op": "add", "path": f"/tasks/{task_id}", "value": {"label": "sales report", "percent": 0}}])
        for pct, stage in ((25, "loading orders"), (55, "aggregating by month"), (85, "rendering"), (100, "done")):
            self._sleep(6)
            yield custom(UI_UPDATE, slot="progress", props={"percent": pct, "label": f"Sales report · {region} — {stage}"})
            yield ev(STATE_DELTA, delta=[{"op": "replace", "path": f"/tasks/{task_id}/percent", "value": pct}])
        yield from self._tool_call("build_sales_report", {"region": region}, tools.build_sales_report)
        data = self._last_result
        yield self._report_render(flavor, data)
        yield ev(STEP_FINISHED, step="build_report")

    def _report_render(self, flavor: str, data: Dict[str, Any]) -> Event:
        title = f"Sales · {data['region']}"
        if flavor == "static":
            return self._render(flavor, "main", component="DataTable", props={"title": title, "columns": data["columns"], "rows": data["rows"]})
        if flavor == "declarative":
            layout = {
                "type": "Card",
                "props": {"title": title},
                "children": [
                    {"type": "BarChart", "props": {"title": "Revenue by month ($k)", "series": data["series"]}},
                    {"type": "DataTable", "props": {"columns": data["columns"], "rows": data["rows"]}},
                ],
            }
            return self._render(flavor, "main", layout=layout)
        head = "".join(f"<th style='text-align:left;padding:4px 8px'>{html.escape(c)}</th>" for c in data["columns"])
        body = "".join("<tr>" + "".join(f"<td style='padding:4px 8px'>{html.escape(str(c))}</td>" for c in r) + "</tr>" for r in data["rows"])
        return self._render(flavor, "main", html=f"<h3 style='font-family:system-ui'>{html.escape(title)}</h3><table style='font-family:system-ui;border-collapse:collapse'><tr>{head}</tr>{body}</table>")


def collect(events: Iterator[Event]) -> List[Dict[str, Any]]:
    """Drain a run into plain dicts (handy in tests and scripts)."""
    return [e.to_dict() for e in events]
