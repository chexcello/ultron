# Workspace action outcomes

Chat does not treat the model's wording as proof that a workspace change happened. It executes an allow-listed tool, waits for the backend result, and only reports a mutation as completed when the result indicates success.

The shared result classifier accepts successful legacy tool payloads, including responses with `error: null`. It treats a non-empty `error`, `ok: false`, `success: false`, approval-required or unknown outcomes, and nonzero command exit codes as non-success. This keeps the lightweight router, routed workspace tools, and the main-model tool path from disagreeing about the same structured result.

SQLite-backed workspace tools commit before returning their result. Failed or unconfirmed outcomes are not cached as successful duplicate actions, and the response distinguishes an approval requirement or command failure from a saved change. A timeout or interrupted external operation can still have an ambiguous outcome; ULTRON must not claim success in that case.

## Shared execution engine

Every web workspace tool, including scheduled-task tools, runs through `workspace_tools.execute_tool()`. The engine applies the same steps to each call:

- It checks that the tool name is allow-listed and the arguments are a JSON object.
- It resolves a record by id, title, target, or recent workspace context, then removes selector keys the handler does not accept. A supplied id wins when the model sends both an id and a title.
- Each handler validates its own arguments and returns a structured result. Unknown arguments are rejected before any database or file change.
- Database tools run on a private SQLite connection with `foreign_keys` and a 15-second busy timeout. A failed call rolls back, and read-only calls retry once when SQLite reports a lock.
- An unexpected handler error is logged and returned as a clear `ToolError`. It is never reported as a saved change.
- Project files are written through a temporary file and `os.replace`, with a per-file lock for read-modify-write edits. Concurrent writes cannot leave a half-written file or corrupt an edit.

Scheduled-task tools are in `workspace_tools.SCHEDULED_TASK_TOOLS` and use the same validation and error path as other workspace tools. The Chat router and the main-model tool loop call the same engine, so a tool behaves the same on every path.
