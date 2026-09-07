"""The component registry.

Generative UI is not an LLM writing HTML. Developers pre-build components
for the interactions agents keep needing - progress indicators, dialogs,
data tables, charts, cards - and describe them here. At run time the agent
picks a component and fills in the data; the frontend already knows how
to render it.

Three flavors are supported and the registry validates all of them:

* **static** - the agent names one registered component and supplies its
  props. Maximum control and consistency.
* **declarative** - the agent assembles a small layout tree out of registry
  *primitives* (``Card``, ``Heading``, ``Metric``, ``List``, ``Text``).
  Flexible but still predictable, because only registered nodes exist.
* **open-ended** - the agent returns raw HTML which the frontend renders in
  a sandboxed iframe. Maximum flexibility, minimum control.

The schemas are deliberately small (types + required keys) so they stay
readable inside an LLM prompt; ``describe_for_prompt()`` renders them.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

FLAVORS = ("static", "declarative", "open-ended")

# Prop schema mini-language: {"prop": "type"} where type is one of
# str, int, float, number, bool, list, dict, or "list[dict]"; a trailing "?"
# marks the prop optional.
COMPONENTS: Dict[str, Dict[str, Any]] = {
    "WeatherCard": {
        "description": "Current conditions and a short forecast for one city.",
        "props": {"city": "str", "temp_c": "number", "condition": "str", "forecast": "list[dict]?"},
    },
    "ConfirmationDialog": {
        "description": "A modal that describes a sensitive action and waits for approve/reject. The agent pauses until the user decides.",
        "props": {"dialog_id": "str", "title": "str", "body": "str", "approve_label": "str?", "reject_label": "str?"},
    },
    "ProgressIndicator": {
        "description": "A labelled progress bar for a long-running task; updated through state deltas.",
        "props": {"task_id": "str", "label": "str", "percent": "number"},
    },
    "DataTable": {
        "description": "A table with column headers and rows of cells.",
        "props": {"title": "str?", "columns": "list", "rows": "list"},
    },
    "BarChart": {
        "description": "A simple bar chart: one label and one numeric value per bar.",
        "props": {"title": "str?", "series": "list[dict]"},
    },
    "Receipt": {
        "description": "A confirmation record for a completed action with key/value lines.",
        "props": {"title": "str", "lines": "list[dict]", "reference": "str?"},
    },
}

# Primitives for the declarative flavor. "children" nodes are validated recursively.
PRIMITIVES: Dict[str, Dict[str, Any]] = {
    "Card": {"props": {"title": "str?"}, "children": True},
    "Heading": {"props": {"text": "str"}, "children": False},
    "Text": {"props": {"text": "str"}, "children": False},
    "Metric": {"props": {"label": "str", "value": "str"}, "children": False},
    "List": {"props": {"items": "list"}, "children": False},
    "Row": {"props": {}, "children": True},
}

_TYPE_CHECKS = {
    "str": lambda v: isinstance(v, str),
    "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "float": lambda v: isinstance(v, float),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "bool": lambda v: isinstance(v, bool),
    "list": lambda v: isinstance(v, list),
    "dict": lambda v: isinstance(v, dict),
    "list[dict]": lambda v: isinstance(v, list) and all(isinstance(i, dict) for i in v),
}


class RegistryError(ValueError):
    pass


def _check_props(kind: str, schema: Dict[str, str], props: Dict[str, Any]) -> None:
    if not isinstance(props, dict):
        raise RegistryError(f"{kind}: props must be an object")
    for name, spec in schema.items():
        optional = spec.endswith("?")
        typ = spec.rstrip("?")
        if name not in props:
            if optional:
                continue
            raise RegistryError(f"{kind}: missing required prop {name!r}")
        if not _TYPE_CHECKS[typ](props[name]):
            raise RegistryError(f"{kind}: prop {name!r} must be {typ}")
    unknown = set(props) - set(schema)
    if unknown:
        raise RegistryError(f"{kind}: unknown props {sorted(unknown)}")


def validate_component(component: str, props: Dict[str, Any]) -> None:
    """Static flavor: one registered component with valid props."""
    if component not in COMPONENTS:
        raise RegistryError(f"unknown component {component!r}; registered: {sorted(COMPONENTS)}")
    _check_props(component, COMPONENTS[component]["props"], props)


def validate_layout(node: Dict[str, Any], depth: int = 0) -> None:
    """Declarative flavor: a tree of primitives (or leaf components)."""
    if depth > 6:
        raise RegistryError("layout nesting too deep")
    if not isinstance(node, dict) or "type" not in node:
        raise RegistryError("layout node must be an object with a 'type'")
    kind = node["type"]
    props = node.get("props", {})
    children = node.get("children", [])
    if kind in PRIMITIVES:
        _check_props(kind, PRIMITIVES[kind]["props"], props)
        if children and not PRIMITIVES[kind]["children"]:
            raise RegistryError(f"{kind} cannot have children")
        if not isinstance(children, list):
            raise RegistryError(f"{kind}: children must be a list")
        for child in children:
            validate_layout(child, depth + 1)
    elif kind in COMPONENTS:
        validate_component(kind, props)
        if children:
            raise RegistryError(f"{kind} is a leaf component and cannot have children")
    else:
        raise RegistryError(f"unknown layout node {kind!r}")


def validate_html(html: str, max_bytes: int = 20_000) -> None:
    """Open-ended flavor: only size and a few obvious script hazards are checked;
    the frontend sandboxes the iframe (no scripts, no same-origin)."""
    if not isinstance(html, str) or not html.strip():
        raise RegistryError("html must be a non-empty string")
    if len(html.encode("utf-8")) > max_bytes:
        raise RegistryError(f"html exceeds {max_bytes} bytes")
    lowered = html.lower()
    for marker in ("<script", "javascript:", "onerror=", "onload="):
        if marker in lowered:
            raise RegistryError(f"html contains disallowed token {marker!r}")


def validate_render(flavor: str, payload: Dict[str, Any]) -> None:
    """Validate a ``ui.render`` payload for the given flavor."""
    if flavor not in FLAVORS:
        raise RegistryError(f"unknown flavor {flavor!r}")
    if flavor == "static":
        validate_component(payload.get("component", ""), payload.get("props", {}))
    elif flavor == "declarative":
        validate_layout(payload.get("layout", {}))
    else:
        validate_html(payload.get("html", ""))


def describe_for_prompt(include_primitives: bool = True) -> str:
    """Compact registry description for an LLM planner prompt."""
    lines = ["Registered components (name: props):"]
    for name, spec in COMPONENTS.items():
        props = ", ".join(f"{k}: {v}" for k, v in spec["props"].items())
        lines.append(f"- {name} — {spec['description']} Props: {props}")
    if include_primitives:
        lines.append("Layout primitives for declarative layouts: " + ", ".join(PRIMITIVES))
    return "\n".join(lines)


def registry_json() -> Dict[str, Any]:
    return {"flavors": list(FLAVORS), "components": COMPONENTS, "primitives": PRIMITIVES}
