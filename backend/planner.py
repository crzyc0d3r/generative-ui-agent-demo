"""Optional LLM planner: let a model choose the component and fill the props.

The scripted agent hard-codes "weather data -> WeatherCard". In a real app
the model makes that choice. This planner shows the shape of that call:
the registry description goes into the prompt, the model must answer with
JSON naming one registered component (static flavor) or a layout tree
(declarative flavor), and the answer is validated against the registry
before anything reaches the frontend. Invalid output is rejected, not
rendered - that is what keeps generative UI predictable.

Configured through the environment (no key is stored in the repo):

    GENUI_BASE_URL   OpenAI-compatible endpoint (default https://api.openai.com/v1)
    GENUI_API_KEY    bearer token
    GENUI_MODEL      model name (default gpt-4.1-mini)

    python -m backend.planner "weather in Oslo" --flavor declarative
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Dict

from . import tools
from .registry import RegistryError, describe_for_prompt, validate_render

SYSTEM_PROMPT = """You are the UI planner for an agent. You never write HTML.
Given the user's request and the tool result, choose how to present it using ONLY the registry below.

{registry}

Answer with JSON only.
For flavor "static":      {{"component": "<name>", "props": {{...}}, "text": "<one short sentence for the chat>"}}
For flavor "declarative": {{"layout": {{"type": "Card", "props": {{...}}, "children": [...]}}, "text": "<one short sentence>"}}
Props must match the registry types exactly; do not invent props."""


class LLMPlanner:
    def __init__(self, base_url: str | None = None, api_key_env: str = "GENUI_API_KEY", model: str | None = None, timeout: float = 30.0):
        self.base_url = (base_url or os.environ.get("GENUI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = os.environ.get(api_key_env, "")
        self.model = model or os.environ.get("GENUI_MODEL", "gpt-4.1-mini")
        self.timeout = timeout

    def plan(self, request: str, tool_result: Dict[str, Any], flavor: str = "static") -> Dict[str, Any]:
        if flavor not in ("static", "declarative"):
            raise ValueError("the planner only produces static or declarative renders")
        body = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT.format(registry=describe_for_prompt())},
                {"role": "user", "content": f"flavor: {flavor}\nrequest: {request}\ntool result: {json.dumps(tool_result)}"},
            ],
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"planner request failed: {exc}") from exc
        text = payload["choices"][0]["message"]["content"]
        return parse_plan(text, flavor)


def parse_plan(text: str, flavor: str) -> Dict[str, Any]:
    """Parse and validate a planner reply; raises RegistryError on anything off-registry."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise RegistryError("planner reply contains no JSON object")
    plan = json.loads(text[start : end + 1])
    render = {k: v for k, v in plan.items() if k in ("component", "props", "layout")}
    validate_render(flavor, render)
    return {"render": render, "text": plan.get("text", "")}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("request")
    parser.add_argument("--flavor", choices=["static", "declarative"], default="static")
    args = parser.parse_args(argv)
    if not os.environ.get("GENUI_API_KEY"):
        print("GENUI_API_KEY is not set; the planner needs an OpenAI-compatible endpoint.", file=sys.stderr)
        return 2
    if "weather" in args.request.lower():
        city = args.request.lower().split("weather in", 1)[-1].strip(" ?.!") or "Lisbon"
        result = tools.get_weather(city)
    elif any(k in args.request.lower() for k in ("report", "sales")):
        result = tools.build_sales_report()
    else:
        result = {"message": args.request}
    plan = LLMPlanner().plan(args.request, result, args.flavor)
    print(json.dumps(plan, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
