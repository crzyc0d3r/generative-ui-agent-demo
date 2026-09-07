"""Offline tests for the registry, the event stream, the decision round-trip and the HTTP server."""

import json
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import registry  # noqa: E402
from backend.agent import Agent, collect  # noqa: E402
from backend.events import DecisionBus  # noqa: E402
from backend.planner import parse_plan  # noqa: E402
from backend.server import make_handler  # noqa: E402


def types(events):
    return [e["type"] if e["type"] != "CUSTOM" else f"CUSTOM:{e['name']}" for e in events]


def renders(events):
    return [e["value"] for e in events if e["type"] == "CUSTOM" and e["name"] == "ui.render"]


class RegistryTests(unittest.TestCase):
    def test_static_component_validation(self):
        registry.validate_component("WeatherCard", {"city": "Oslo", "temp_c": 3, "condition": "Snow"})
        with self.assertRaises(registry.RegistryError):
            registry.validate_component("WeatherCard", {"city": "Oslo"})  # missing temp_c
        with self.assertRaises(registry.RegistryError):
            registry.validate_component("WeatherCard", {"city": "Oslo", "temp_c": "3", "condition": "Snow"})
        with self.assertRaises(registry.RegistryError):
            registry.validate_component("WeatherCard", {"city": "Oslo", "temp_c": 3, "condition": "Snow", "extra": 1})
        with self.assertRaises(registry.RegistryError):
            registry.validate_component("Hologram", {})

    def test_declarative_layout_validation(self):
        layout = {"type": "Card", "props": {"title": "t"}, "children": [
            {"type": "Row", "children": [{"type": "Metric", "props": {"label": "a", "value": "1"}}]},
            {"type": "List", "props": {"items": ["x"]}},
            {"type": "BarChart", "props": {"series": [{"label": "a", "value": 1}]}},
        ]}
        registry.validate_layout(layout)
        with self.assertRaises(registry.RegistryError):
            registry.validate_layout({"type": "Metric", "props": {"label": "a", "value": "1"}, "children": [{"type": "Text", "props": {"text": "x"}}]})
        with self.assertRaises(registry.RegistryError):
            registry.validate_layout({"type": "Widget"})
        with self.assertRaises(registry.RegistryError):
            registry.validate_layout({"type": "WeatherCard", "props": {"city": "x", "temp_c": 1, "condition": "y"}, "children": [{"type": "Text", "props": {"text": "no"}}]})

    def test_open_ended_html_validation(self):
        registry.validate_html("<b>hi</b>")
        for bad in ("", "<script>alert(1)</script>", "<img onerror=x>", "a" * 30_000):
            with self.assertRaises(registry.RegistryError):
                registry.validate_html(bad)

    def test_prompt_description_lists_components(self):
        text = registry.describe_for_prompt()
        for name in registry.COMPONENTS:
            self.assertIn(name, text)


class AgentFlowTests(unittest.TestCase):
    def test_weather_static_flow(self):
        events = collect(Agent().run("weather in Lisbon", "static"))
        t = types(events)
        self.assertEqual(t[0], "RUN_STARTED")
        self.assertEqual(t[-1], "RUN_FINISHED")
        self.assertIn("TOOL_CALL_START", t)
        self.assertIn("TOOL_CALL_RESULT", t)
        self.assertLess(t.index("TEXT_MESSAGE_START"), t.index("TOOL_CALL_START"))
        r = renders(events)
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["component"], "WeatherCard")
        self.assertEqual(r[0]["props"]["city"], "Lisbon")
        self.assertEqual(r[0]["slot"], "main")

    def test_same_scenario_in_every_flavor(self):
        for flavor in registry.FLAVORS:
            r = renders(collect(Agent().run("weather in Oslo", flavor)))
            self.assertEqual(r[0]["flavor"], flavor, flavor)
            if flavor == "static":
                self.assertIn("props", r[0])
            elif flavor == "declarative":
                self.assertEqual(r[0]["layout"]["type"], "Card")
            else:
                self.assertIn("<h3", r[0]["html"])

    def test_transfer_waits_for_approval_then_renders_receipt(self):
        bus = DecisionBus()
        agent = Agent(bus, decision_timeout_s=5)
        seen = []
        gen = agent.run("transfer $250 to Alice", "static")
        for e in gen:
            seen.append(e.to_dict())
            if e.type == "CUSTOM" and e.payload["name"] == "ui.await_decision":
                dialog_id = e.payload["value"]["dialog_id"]
                bus.submit(dialog_id, {"decision": "approve"})
        t = types(seen)
        self.assertIn("CUSTOM:ui.await_decision", t)
        r = renders(seen)
        self.assertEqual([x["component"] for x in r], ["ConfirmationDialog", "Receipt"])
        self.assertEqual(r[0]["slot"], "dialog")
        self.assertIn("TOOL_CALL_START", t[t.index("CUSTOM:ui.await_decision"):])
        outcomes = [e.get("outcome") for e in seen if e["type"] == "STEP_FINISHED"]
        self.assertEqual(outcomes, ["approved"])
        self.assertEqual(r[1]["props"]["lines"][0]["value"], "$250.00")

    def test_transfer_rejected_sends_nothing(self):
        bus = DecisionBus()
        seen = []
        for e in Agent(bus, decision_timeout_s=5).run("please send 40 dollars to Bob", "declarative"):
            seen.append(e.to_dict())
            if e.type == "CUSTOM" and e.payload["name"] == "ui.await_decision":
                bus.submit(e.payload["value"]["dialog_id"], {"decision": "reject"})
        self.assertNotIn("TOOL_CALL_START", types(seen))
        self.assertEqual([e.get("outcome") for e in seen if e["type"] == "STEP_FINISHED"], ["rejected"])
        self.assertEqual(len(renders(seen)), 1)  # only the dialog

    def test_transfer_times_out(self):
        events = collect(Agent(DecisionBus(), decision_timeout_s=0.05).run("transfer $5 to Carol", "static"))
        self.assertEqual([e.get("outcome") for e in events if e["type"] == "STEP_FINISHED"], ["timeout"])
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")

    def test_decision_submitted_before_wait_is_kept(self):
        bus = DecisionBus()
        bus.submit("dlg_early", {"decision": "approve"})
        self.assertEqual(bus.wait("dlg_early", 0.1)["decision"], "approve")
        self.assertIsNone(bus.wait("dlg_none", 0.01))
        self.assertEqual(bus.pending(), 0)

    def test_report_streams_progress_and_state_deltas(self):
        events = collect(Agent().run("sales report for EMEA", "declarative"))
        updates = [e["value"]["props"]["percent"] for e in events if e["type"] == "CUSTOM" and e["name"] == "ui.update"]
        self.assertEqual(updates, [25, 55, 85, 100])
        deltas = [e for e in events if e["type"] == "STATE_DELTA"]
        self.assertGreaterEqual(len(deltas), 5)
        r = renders(events)
        self.assertEqual(r[0]["component"], "ProgressIndicator")
        self.assertEqual(r[1]["layout"]["children"][0]["type"], "BarChart")

    def test_unknown_request_is_plain_text(self):
        events = collect(Agent().run("tell me a joke", "static"))
        self.assertEqual(renders(events), [])
        self.assertIn("TEXT_MESSAGE_CONTENT", types(events))

    def test_bad_flavor_rejected(self):
        with self.assertRaises(ValueError):
            list(Agent().run("weather in Rome", "magic"))

    def test_sse_encoding(self):
        first = next(Agent().run("hi", "static"))
        frame = first.to_sse()
        self.assertTrue(frame.startswith("data: ") and frame.endswith("\n\n"))
        self.assertEqual(json.loads(frame[6:])["type"], "RUN_STARTED")


class PlannerParsingTests(unittest.TestCase):
    def test_valid_static_plan(self):
        plan = parse_plan('```json {"component": "WeatherCard", "props": {"city": "Oslo", "temp_c": 2, "condition": "Snow"}, "text": "Cold."} ```', "static")
        self.assertEqual(plan["render"]["component"], "WeatherCard")
        self.assertEqual(plan["text"], "Cold.")

    def test_off_registry_plan_is_rejected(self):
        with self.assertRaises(registry.RegistryError):
            parse_plan('{"component": "Hologram", "props": {}}', "static")
        with self.assertRaises(registry.RegistryError):
            parse_plan('{"layout": {"type": "Marquee"}}', "declarative")
        with self.assertRaises(registry.RegistryError):
            parse_plan("no json", "static")


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agent = Agent(DecisionBus(), pace_s=0.0, decision_timeout_s=5)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.agent))
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _post(self, path, body):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
        return urllib.request.urlopen(req, timeout=10)

    def _stream(self, body):
        with self._post("/run", body) as resp:
            self.assertEqual(resp.headers["Content-Type"], "text/event-stream")
            raw = resp.read().decode("utf-8")
        return [json.loads(line[6:]) for line in raw.split("\n") if line.startswith("data: ")]

    def test_index_registry_and_health(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/", timeout=10) as resp:
            self.assertIn(b"Generative UI agent demo", resp.read())
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/registry", timeout=10) as resp:
            reg = json.loads(resp.read())
        self.assertIn("WeatherCard", reg["components"])
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/healthz", timeout=10) as resp:
            self.assertTrue(json.loads(resp.read())["ok"])

    def test_run_streams_events(self):
        events = self._stream({"message": "weather in Rome", "flavor": "static"})
        self.assertEqual(events[0]["type"], "RUN_STARTED")
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertTrue(any(e["type"] == "CUSTOM" and e["name"] == "ui.render" for e in events))

    def test_decision_round_trip_over_http(self):
        result = {}

        def runner():
            result["events"] = self._stream({"message": "transfer $10 to Dana", "flavor": "static"})

        t = threading.Thread(target=runner)
        t.start()
        # wait until the agent is blocked on the dialog, then answer it over HTTP
        import time

        for _ in range(100):
            if self.agent.bus.pending():
                break
            time.sleep(0.02)
        dialog_id = next(iter(self.agent.bus._queues))
        with self._post("/decision", {"dialog_id": dialog_id, "decision": "approve"}) as resp:
            self.assertTrue(json.loads(resp.read())["ok"])
        t.join(timeout=10)
        outcomes = [e.get("outcome") for e in result["events"] if e["type"] == "STEP_FINISHED"]
        self.assertEqual(outcomes, ["approved"])

    def test_bad_requests(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/run", {"message": "", "flavor": "static"})
        self.assertEqual(ctx.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/decision", {"dialog_id": "x", "decision": "maybe"})
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
