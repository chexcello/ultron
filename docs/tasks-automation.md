# Scheduled Tasks and Automation

ULTRON's **Tasks** tab manages scheduled AI work. Scheduled tasks are stored in SQLite and run in the ULTRON backend, not in a browser timer; closing the tab does not stop them. The backend must remain running.

## Create and manage tasks

Create a scheduled task from the Tasks form or ask in Chat:

- “Every morning at 7 AM, research AI news and prepare a briefing.”
- “Every Friday at 9 AM, review my project progress.”
- “Tomorrow at 9 AM, research this topic and provide a cited summary.”
- “Every 2 hours, check the project build.”

Chat understands one-time `today`/`tomorrow` schedules, daily schedules, named weekdays, weekdays/weekends, monthly dates, and intervals in minutes, hours, days, or weeks. If a necessary date, time, or monthly day is missing, ULTRON asks instead of registering an incomplete task. Numeric clock times should include AM/PM or use `HH:MM`. Explicit IANA zones such as `in America/New_York` and `in UTC` are accepted in Chat; the default is `Asia/Jakarta`.

The dashboard supports one-time, daily, weekly, monthly, and custom interval schedules, plus timezone selection, editing, pause/resume, run-now, cancellation, retry, deletion, and execution history. Interval schedules range from 5 minutes to one year. Monthly dates that do not occur in a month (for example, the 31st in February) run in the next month that has that date. A nonexistent local wall-clock time on a daylight-saving transition is skipped for recurring schedules and rejected for a one-time schedule; an ambiguous time uses its first occurrence.

Chat can list scheduled tasks and handle explicit commands such as “pause task AI news briefing”, “resume task AI news briefing”, “run task AI news briefing now”, “delete task AI news briefing”, and “change scheduled task AI news briefing to every Monday at 8 AM”. A title match must be unique before a change is applied.

## Execution and recovery

- The scheduler atomically claims each occurrence in SQLite and uses a unique `(task, scheduled time)` key to prevent duplicate execution across app workers.
- At most two task executions are active per backend process. Model inference for scheduled runs is serialized to limit memory contention; ordinary chat requests remain on their normal request path.
- If the backend is offline during several recurring occurrences, it queues one catch-up run for the missed schedule and advances to the next future occurrence rather than flooding the machine with stale runs.
- A task failure is retried up to three total attempts with a short backoff. Interrupted runs are reclaimed after their worker lease expires. Repeated failure is visible in the dashboard and stops that task until it is resumed or retried.
- Cancellation is cooperative: queued work is stopped immediately; a running task checks for cancellation between work stages and streamed model output.
- Each run stores status, progress, timestamps, attempts, errors, and its result. The most recent completed result may be included in the next recurrence as explicitly dated historical context; it is not treated as current evidence.
- Completion and final failure create in-app notifications. Optional desktop notifications can be enabled from the notification panel.
- Completed summaries and failures appear in the notification center, and full results remain in task execution history. Clicking a desktop notification opens its specific summary in ULTRON's notification center; scheduled summaries are not automatically copied to **Documents**.

## What scheduled runs can do

Runs use the selected main Ollama model and existing ULTRON workspace and web-search services:

- Instructions that ask for research or current information search for up to five web results, fetch readable pages concurrently where available, and ask the selected model for a cited synthesis. Sources and the full result remain in task history and notifications, not automatically added to **Documents** or **Deep Research**.
- Project/workspace reviews read active projects and task records. Other instructions use the selected model to produce a result.

Runs save completed output in task history and notifications. They do **not** send messages, execute shell commands, make purchases, alter Git state, delete workspace records, or perform other sensitive external actions. Such actions require interactive user involvement and are not available to the background executor.

Web research requires web search to be enabled in Settings. If the selected model, Ollama service, or web search is unavailable, the run fails explicitly and follows the retry policy; it is not marked successful with an empty result.

## API

- `GET|POST /api/scheduled-tasks`
- `GET|PATCH|DELETE /api/scheduled-tasks/<task_id>`
- `POST /api/scheduled-tasks/<task_id>/pause`
- `POST /api/scheduled-tasks/<task_id>/resume`
- `POST /api/scheduled-tasks/<task_id>/run-now`
- `POST /api/scheduled-tasks/<task_id>/cancel`
- `POST /api/scheduled-tasks/<task_id>/runs/<run_id>/retry`
- `GET /api/notifications` includes task completion/failure notifications. Add `?notification=<id>` to include and expand one specific notification, even if it is older than the latest 40.

The scheduler starts with the Flask application. `TASKS_WORKER=False` disables it for tests or controlled deployments; production runs should leave it enabled. Existing manual tasks and project data are kept separate from scheduled instructions and execution history.
