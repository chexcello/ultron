# Workspace action outcomes

Chat does not treat the model's wording as proof that a workspace change happened. It executes an allow-listed tool, waits for the backend result, and only reports a mutation as completed when the result indicates success.

The shared result classifier accepts successful legacy tool payloads, including responses with `error: null`. It treats a non-empty `error`, `ok: false`, `success: false`, approval-required or unknown outcomes, and nonzero command exit codes as non-success. This keeps the lightweight router, routed workspace tools, and the main-model tool path from disagreeing about the same structured result.

SQLite-backed workspace tools commit before returning their result. Failed or unconfirmed outcomes are not cached as successful duplicate actions, and the response distinguishes an approval requirement or command failure from a saved change. A timeout or interrupted external operation can still have an ambiguous outcome; ULTRON must not claim success in that case.
