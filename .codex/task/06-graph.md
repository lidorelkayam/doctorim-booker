# 06 LangGraph and checkpoints

**Depends on** 02, 04, and 05.

Create `graph.py` with typed graph state and nodes for deterministic action routing, availability, and reporting. Use a persistent SQLite checkpointer and stable thread identification for each run. Wire the Browser MCP and Telegram notification MCP with explicit contracts. Maintain status and monitoring state across runs.

Use the [runtime specification](../spec/runtime.md) for the parent `BookingState` and browser-result routing. Task 09 implements the separate SMS subgraph. Keep its authentication fields out of `BookingState`.

## Acceptance

- A manual check and a simulated scheduled check reach the correct read-only graph path.
- The graph records `no_slots`, `login_required`, and `unknown_screen` distinctly. The runtime exposes a separate route for verified `otp_required` when task 09 is wired.
- Graph status survives reopening the SQLite database. Secrets and raw page data stay outside it.
- Fakes prove that a manual check stays read-only with auto mode selected.
