"""Generative UI demo backend.

- ``registry``  – the pre-built component registry (ids, prop schemas, flavors)
- ``events``    – AG-UI-style event types and the SSE encoder
- ``agent``     – a scripted agent that emits text, tool calls, state and UI events
- ``planner``   – optional LLM planner that picks components from the registry
- ``server``    – stdlib HTTP server: static frontend, /run (SSE), /decision, /registry
"""
