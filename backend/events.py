"""Event protocol between the agent and the frontend.

Components alone are not enough: the agent has to push updates out and get
user decisions back, in real time. The event names below follow the
AG-UI protocol (https://github.com/ag-ui-protocol/ag-ui) - lifecycle,
text-message, tool-call and state events, plus ``CUSTOM`` events that carry
the generative-UI payloads:

* ``ui.render``          – show a component / layout / html in a named slot
* ``ui.update``          – patch the props of a slot already on screen
* ``ui.await_decision``  – the run is paused until the user answers a dialog

Events are streamed as Server-Sent Events (``data: <json>\\n\\n``). The
decision comes back on a separate ``POST /decision`` request and is
delivered to the waiting run through :class:`DecisionBus`.
"""

from __future__ import annotations

import json
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, Optional

# Lifecycle
RUN_STARTED = "RUN_STARTED"
RUN_FINISHED = "RUN_FINISHED"
RUN_ERROR = "RUN_ERROR"
STEP_STARTED = "STEP_STARTED"
STEP_FINISHED = "STEP_FINISHED"
# Text
TEXT_MESSAGE_START = "TEXT_MESSAGE_START"
TEXT_MESSAGE_CONTENT = "TEXT_MESSAGE_CONTENT"
TEXT_MESSAGE_END = "TEXT_MESSAGE_END"
# Tools
TOOL_CALL_START = "TOOL_CALL_START"
TOOL_CALL_ARGS = "TOOL_CALL_ARGS"
TOOL_CALL_END = "TOOL_CALL_END"
TOOL_CALL_RESULT = "TOOL_CALL_RESULT"
# State
STATE_SNAPSHOT = "STATE_SNAPSHOT"
STATE_DELTA = "STATE_DELTA"
# Anything app-specific
CUSTOM = "CUSTOM"

UI_RENDER = "ui.render"
UI_UPDATE = "ui.update"
UI_AWAIT_DECISION = "ui.await_decision"


@dataclass
class Event:
    type: str
    payload: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {"type": self.type, "timestamp": round(self.timestamp, 3), **self.payload}

    def to_sse(self) -> str:
        return f"data: {json.dumps(self.to_dict(), ensure_ascii=False)}\n\n"


def ev(type_: str, **payload: Any) -> Event:
    return Event(type=type_, payload=payload)


def custom(name: str, **value: Any) -> Event:
    return Event(type=CUSTOM, payload={"name": name, "value": value})


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class DecisionBus:
    """Delivers user decisions (dialog answers) to the run that is waiting for them.

    The frontend answers a ``ConfirmationDialog`` with ``POST /decision``;
    the HTTP handler calls :meth:`submit`, the agent thread is blocked in
    :meth:`wait`. Decisions submitted before anyone waits are kept, so
    fast clicks are not lost.
    """

    def __init__(self):
        self._queues: Dict[str, "queue.Queue[Dict[str, Any]]"] = {}
        self._lock = threading.Lock()

    def _queue(self, dialog_id: str) -> "queue.Queue[Dict[str, Any]]":
        with self._lock:
            return self._queues.setdefault(dialog_id, queue.Queue())

    def submit(self, dialog_id: str, decision: Dict[str, Any]) -> None:
        self._queue(dialog_id).put(decision)

    def wait(self, dialog_id: str, timeout: float) -> Optional[Dict[str, Any]]:
        try:
            return self._queue(dialog_id).get(timeout=timeout)
        except queue.Empty:
            return None
        finally:
            with self._lock:
                self._queues.pop(dialog_id, None)

    def pending(self) -> int:
        with self._lock:
            return len(self._queues)


def encode_stream(events: Iterator[Event]) -> Iterator[bytes]:
    for e in events:
        yield e.to_sse().encode("utf-8")
