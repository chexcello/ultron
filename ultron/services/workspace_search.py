"""Small, request-scoped retrieval across Ultron's local workspace."""

import re
from datetime import date, datetime, timedelta

SEARCH_TYPES = {
    "tasks": ("task", "Task"),
    "projects": ("project", "Project"),
    "documents": ("document", "Document"),
    "notes": ("note", "Note"),
    "folders": ("folder", "Folder"),
    "conversations": ("conversation", "Conversation"),
    "calendar": ("event", "Calendar"),
    "memories": ("memory", "Memory"),
    "research": ("research", "Deep Research"),
}


_STOPWORDS = set("a an and are as at be been book by can current do for from have how i in is it me my of on or our please say the this to we what when where which who find show tell summarize summary discuss discussed working about documents document notes note calendar events event recent recently week tomorrow prioritize priority status textbook".split())


def _terms(query):
    return [term for term in re.findall(r"[\w-]{2,}", query.casefold()) if term not in _STOPWORDS][:12]


def _snippet(text, terms, limit=260):
    text = " ".join((text or "").split())
    lowered = text.casefold()
    positions = [lowered.find(term) for term in terms if lowered.find(term) >= 0]
    start = max(0, min(positions) - 90) if positions else 0
    excerpt = text[start : start + limit]
    return ("…" if start else "") + excerpt + ("…" if start + limit < len(text) else "")


def search_workspace(db, query, types=None, limit=40):
    """Search indexed workspace rows, with a bounded LIKE fallback."""
    limit = min(max(int(limit), 1), 100)
    terms = _terms(query)
    if not terms:
        return {"results": [], "fts": _has_fts(db)}
    requested = set(types or SEARCH_TYPES)
    requested.intersection_update(SEARCH_TYPES)
    if not requested:
        return {"results": [], "fts": False}
    placeholders = ",".join("?" for _ in requested)
    results = []
    used_fts = False
    try:
        match = " AND ".join('"' + term.replace('"', '""') + '"*' for term in terms)
        rows = db.execute(
            f"SELECT source, item_id, title, snippet(workspace_fts,3,'','', '…',12) AS excerpt, bm25(workspace_fts) AS rank "
            f"FROM workspace_fts WHERE workspace_fts MATCH ? AND source IN ({placeholders}) "
            "ORDER BY rank LIMIT ?",
            [match, *[SEARCH_TYPES[k][0] for k in requested], limit],
        ).fetchall()
        used_fts = True
        for row in rows:
            item = _resolve(db, row["source"], row["item_id"], row["title"], "")
            if item:
                item["snippet"] = " ".join((row["excerpt"] or "").split()) or item["snippet"]
                results.append(item)
    except Exception:
        rows = []

    if not used_fts:
        def _like(*cols):
            expr = " OR ".join(f"lower(COALESCE({col},'')) LIKE ?" for col in cols)
            clause = " AND ".join(f"({expr})" for _ in terms)
            params = []
            for term in terms:
                params.extend([f"%{term}%"] * len(cols))
            return clause, params

        sources = []
        if "tasks" in requested:
            sources.append(("task", "SELECT 'task',id,title,notes,created_at FROM tasks WHERE 1=1", ("title","notes")))
        if "projects" in requested:
            sources.append(("project", "SELECT 'project',id,name,description || ' ' || notes,updated_at FROM projects WHERE 1=1", ("name","description","notes")))
        if "documents" in requested:
            sources.append(("document", "SELECT 'document', id, title, substr(content,1,1200), updated_at FROM documents WHERE archived = 0", ("title","content")))
        if "notes" in requested:
            sources.append(("note", "SELECT 'note',id,title,substr(content || ' ' || labels,1,1200),updated_at FROM notes WHERE trashed_at IS NULL", ("title","content","labels")))
        if "folders" in requested:
            sources.append(("folder", "SELECT 'folder', id, name, name, created_at FROM document_folders WHERE 1=1", ("name",)))
        if "conversations" in requested:
            sources.append(("conversation", "SELECT 'conversation', c.id, c.title, substr(COALESCE((SELECT m.content FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1),''),1,1200), c.updated_at FROM conversations c WHERE 1=1", ("c.title",)))
            sources.append(("conversation", "SELECT 'conversation', m.conversation_id, c.title, substr(m.content,1,1200), m.created_at FROM messages m JOIN conversations c ON c.id=m.conversation_id WHERE 1=1", ("m.content","c.title")))
        if "calendar" in requested:
            sources.append(("event", "SELECT 'event', id, title, description, start_at FROM events WHERE archived = 0", ("title","description")))
        if "memories" in requested:
            sources.append(("memory", "SELECT 'memory', id, category, content, updated_at FROM memories WHERE active = 1 AND approved = 1", ("content","category")))
        if "research" in requested:
            sources.append(("research", "SELECT 'research',id,title,substr(prompt || ' ' || content,1,1200),created_at FROM research_reports WHERE archived = 0", ("title","prompt","content")))
        for source, sql, cols in sources:
            clause, params = _like(*cols)
            rows = db.execute(f"{sql} AND {clause} ORDER BY 5 DESC LIMIT ?", (*params, limit)).fetchall()
            for row in rows:
                item = _resolve(db, row[0], row[1], row[2], row[3])
                if item:
                    item["snippet"] = _snippet(row[3], terms) or item["snippet"]
                    results.append(item)

    # FTS can produce several matching messages in one conversation; keep the
    # best ranked hit and cap total context/results for low-memory models.
    unique = {}
    for item in results:
        if item:
            key = (item["type"], item["id"])
            unique.setdefault(key, item)
    return {"results": list(unique.values())[: min(max(limit, 1), 100)], "fts": used_fts}


def _resolve(db, source, item_id, title, content):
    try:
        item_id = int(item_id)
    except (TypeError, ValueError):
        return None
    metadata = {}
    if source == "conversation":
        row = db.execute("SELECT title, updated_at FROM conversations WHERE id=?", (item_id,)).fetchone()
        if not row:
            return None
        href = f"/chat/{item_id}"
        title, updated = row["title"], row["updated_at"]
    elif source == "task":
        row = db.execute("SELECT due_date,due_time,status,priority,created_at,archived FROM tasks WHERE id=?", (item_id,)).fetchone()
        if not row or row["archived"]: return None
        href, updated = "/tasks", row["created_at"]
        metadata = {"due_date": row["due_date"], "due_time": row["due_time"], "status": row["status"], "priority": row["priority"]}
    elif source == "project":
        row = db.execute("SELECT status,deadline,updated_at FROM projects WHERE id=?", (item_id,)).fetchone()
        if not row: return None
        href, updated = f"/projects?project={item_id}", row["updated_at"]
        metadata = {"status": row["status"], "deadline": row["deadline"]}
    elif source == "document":
        row = db.execute("SELECT updated_at,archived FROM documents WHERE id=?", (item_id,)).fetchone()
        if not row or row["archived"]: return None
        href, updated = f"/documents?doc={item_id}", row["updated_at"]
    elif source == "note":
        row = db.execute("SELECT updated_at,archived,trashed_at,color,labels FROM notes WHERE id=?", (item_id,)).fetchone()
        if not row or row["trashed_at"]: return None
        href = f"/notes?view=archive&note={item_id}" if row["archived"] else f"/notes?note={item_id}"
        updated = row["updated_at"]
        metadata = {"archived": bool(row["archived"]), "color": row["color"], "labels": row["labels"]}
    elif source == "folder":
        row = db.execute("SELECT created_at FROM document_folders WHERE id=?", (item_id,)).fetchone()
        if not row: return None
        href, updated = f"/documents?folder={item_id}", row["created_at"]
    elif source == "event":
        row = db.execute("SELECT start_at AS updated_at,end_at,archived FROM events WHERE id=?", (item_id,)).fetchone()
        if not row or row["archived"]: return None
        href, updated = f"/calendar?view=day&date={row['updated_at'][:10]}&event={item_id}", row["updated_at"]
        metadata = {"start_at": row["updated_at"], "end_at": row["end_at"]}
    elif source == "memory":
        row = db.execute("SELECT updated_at,active,approved FROM memories WHERE id=?", (item_id,)).fetchone()
        if not row: return None
        href, updated = f"/memory#memory-{item_id}", row["updated_at"]
        metadata = {"active": bool(row["active"]), "approved": bool(row["approved"])}
    elif source == "research":
        row = db.execute("SELECT created_at,archived FROM research_reports WHERE id=?", (item_id,)).fetchone()
        if not row or row["archived"]: return None
        href, updated = f"/research?report={item_id}", row["created_at"]
    else:
        return None
    label = next((label for _, (kind, label) in SEARCH_TYPES.items() if kind == source), source.title())
    return {"type": source, "label": label, "id": item_id, "title": title or label,
            "snippet": " ".join((content or title or "").split())[:260], "href": href,
            "updated_at": updated, "metadata": metadata}


def _explicit_workspace_types(query):
    """Identify workspace areas explicitly named by the user."""
    text = (query or "").casefold()
    patterns = {
        "tasks": r"\b(?:tasks?|to-?dos?|reminders?)\b",
        "projects": r"\bprojects?\b",
        "documents": r"\b(?:documents?|docs?)\b",
        "notes": r"\bnotes?\b",
        "folders": r"\bfolders?\b",
        "conversations": r"\b(?:conversations?|chats?|chat history)\b",
        "calendar": r"\b(?:calendar|events?)\b",
        "research": r"\b(?:research|reports?)\b",
        "memories": r"\bmemories?\b",
        "settings": r"\bsettings?\b",
        "evolution": r"\b(?:evolution|experiences?|learning history)\b",
    }
    return [kind for kind, pattern in patterns.items() if re.search(pattern, text)]


def _is_workspace_listing_request(query):
    """Only bypass the model for unfiltered list/recent requests."""
    text = (query or "").casefold()
    if not re.search(r"\b(?:recent|recently|latest|newest|show|list|find|search|what|which|do i have|give|tell)\b", text):
        return False
    remainder = re.sub(
        r"\b(?:recent|recently|latest|newest|show|list|find|search|what|are|which|do|i|have|give|tell|me|my|any|all|the|a|an|please|can|you|of|in|on|for)\b",
        " ",
        text,
    )
    for pattern in {
        "tasks": r"\b(?:tasks?|to-?dos?|reminders?)\b",
        "projects": r"\bprojects?\b",
        "documents": r"\b(?:documents?|docs?)\b",
        "notes": r"\bnotes?\b",
        "folders": r"\bfolders?\b",
        "conversations": r"\b(?:conversations?|chats?|chat history)\b",
        "calendar": r"\b(?:calendar|events?)\b",
        "research": r"\b(?:research|reports?)\b",
        "memories": r"\bmemories?\b",
        "settings": r"\bsettings?\b",
        "evolution": r"\b(?:evolution|experiences?|learning history)\b",
    }.values():
        remainder = re.sub(pattern, " ", remainder)
    return not re.sub(r"[\W_]+", " ", remainder).strip()


def _direct_workspace_rows(db, kinds, limit):
    """Fetch actual rows for explicit workspace listing/recent requests."""
    queries = {
        "tasks": ("task", "SELECT id,title,notes AS content,created_at AS updated_at FROM tasks WHERE archived=0 ORDER BY created_at DESC,id DESC LIMIT ?"),
        "projects": ("project", "SELECT id,name AS title,description || ' ' || notes AS content,updated_at FROM projects ORDER BY updated_at DESC,id DESC LIMIT ?"),
        "documents": ("document", "SELECT id,title,substr(content,1,1200) AS content,updated_at FROM documents WHERE archived=0 ORDER BY updated_at DESC,id DESC LIMIT ?"),
        "notes": ("note", "SELECT id,title,substr(content || ' ' || labels,1,1200) AS content,updated_at FROM notes WHERE trashed_at IS NULL ORDER BY updated_at DESC,id DESC LIMIT ?"),
        "folders": ("folder", "SELECT id,name AS title,name AS content,created_at AS updated_at FROM document_folders ORDER BY created_at DESC,id DESC LIMIT ?"),
        "conversations": ("conversation", "SELECT c.id,c.title,substr(COALESCE((SELECT m.content FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1),''),1,1200) AS content,c.updated_at FROM conversations c ORDER BY c.updated_at DESC,c.id DESC LIMIT ?"),
        "calendar": ("event", "SELECT id,title,substr(description,1,1200) AS content,start_at AS updated_at FROM events WHERE archived=0 ORDER BY start_at DESC,id DESC LIMIT ?"),
        "research": ("research", "SELECT id,title,substr(prompt || ' ' || content,1,1200) AS content,created_at AS updated_at FROM research_reports WHERE archived=0 ORDER BY created_at DESC,id DESC LIMIT ?"),
    }
    rows = []
    for kind in kinds:
        source, sql = queries[kind]
        for row in db.execute(sql, (limit,)).fetchall():
            item = _resolve(db, source, row["id"], row["title"], row["content"])
            if item:
                rows.append(item)
    rows.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return rows[:limit]


def workspace_listing_items(db, query, limit=8):
    """Return actual rows for explicit workspace listing/recent requests."""
    lower_query = (query or "").casefold()
    kinds = _explicit_workspace_types(lower_query)
    list_request = _is_workspace_listing_request(lower_query)
    if not kinds or not list_request or set(kinds) & {"memories", "settings", "evolution"}:
        return None
    return _direct_workspace_rows(db, kinds, limit)


def workspace_listing_reply(db, query, limit=8):
    """Build a factual response for explicit workspace listing/recent requests."""
    items = workspace_listing_items(db, query, limit)
    return format_workspace_listing_reply(query, items)


def format_workspace_listing_reply(query, items):
    """Build a factual listing response from already-fetched workspace rows."""
    kinds = _explicit_workspace_types((query or "").casefold())
    if items is None:
        return None

    labels = [SEARCH_TYPES[k][1] for k in kinds]
    if not items:
        if len(labels) == 1:
            return f"I couldn't find any saved {labels[0].lower()} entries in your workspace."
        return "I couldn't find saved entries in the requested workspace areas."

    if len(labels) == 1:
        heading = f"Here are the latest {labels[0].lower()} entries I found:"
    else:
        heading = "Here are the latest entries I found in those workspace areas:"
    lines = [heading]
    for item in items:
        updated = (item.get("updated_at") or "")[:10]
        suffix = f" · {updated}" if updated else ""
        lines.append(f"- [{item['title']}]({item['href']}){suffix}")
        if item.get("snippet"):
            lines.append(f"  {item['snippet']}")
    return "\n".join(lines)


def retrieve_context(db, query, max_items=6, max_characters=5000, include_memories=True):
    """Return a bounded set of relevant snippets for an assistant turn."""
    lower_query = (query or "").casefold()
    explicit_types = _explicit_workspace_types(lower_query)
    list_request = _is_workspace_listing_request(lower_query)
    # An explicitly named workspace must not be polluted by other tabs.
    searchable_types = [kind for kind in explicit_types if kind in SEARCH_TYPES and (include_memories or kind != "memories")]
    if explicit_types:
        types = searchable_types
    else:
        types = None if include_memories else [kind for kind in SEARCH_TYPES if kind != "memories"]
    if explicit_types and not types:
        result = {"results": [], "fts": _has_fts(db)}
    else:
        result = search_workspace(db, query, types=types, limit=max_items)
    selected, total = [], 0
    seen = set()

    # Listing/recent requests use direct database rows, not FTS keyword guesses.
    direct_types = [kind for kind in searchable_types if kind != "memories"]
    if direct_types and list_request:
        direct_rows = _direct_workspace_rows(db, direct_types, max_items)
        allowed_sources = {SEARCH_TYPES[k][0] for k in searchable_types}
        for item in direct_rows:
            if item["type"] not in allowed_sources:
                continue
            content = item["snippet"]
            if total + len(content) > max_characters:
                content = content[:max(0, max_characters-total)]
            if content:
                selected.append({**item, "snippet": content})
                seen.add((item["type"], item["id"]))
                total += len(content)

    for item in result["results"]:
        if explicit_types and item["type"] not in {SEARCH_TYPES[k][0] for k in searchable_types}:
            continue
        if (item["type"], item["id"]) in seen:
            continue
        if item["type"] == "memory" and (
            not item["metadata"].get("active") or not item["metadata"].get("approved")
        ):
            continue
        content = item["snippet"]
        if total + len(content) > max_characters:
            content = content[: max(0, max_characters - total)]
        if content:
            selected.append({**item, "snippet": content})
            total += len(content)
            seen.add((item["type"], item["id"]))
        if total >= max_characters:
            break
    terms = _terms(query)
    if any(word in lower_query for word in ("recent", "recently", "working on", "worked on")):
        cutoff = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        note_requested = re.search(r"\bnotes?\b", lower_query) is not None
        recent_order = "CASE WHEN source='note' THEN 0 ELSE 1 END, 5 DESC" if note_requested else "5 DESC"
        recent_rows = db.execute(
            "SELECT * FROM ("
            "SELECT 'document' AS source,id,title,substr(content,1,1200) AS content,updated_at FROM documents WHERE archived=0 AND updated_at>=? "
            "UNION ALL SELECT 'conversation',c.id,c.title,substr(COALESCE((SELECT m.content FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1),''),1,1200) AS content,c.updated_at FROM conversations c WHERE c.updated_at>=? "
            "UNION ALL SELECT 'note',id,title,substr(content || ' ' || labels,1,1200) AS content,updated_at FROM notes WHERE updated_at>=? AND trashed_at IS NULL "
            "UNION ALL SELECT 'event',id,title,substr(description,1,1200) AS content,created_at FROM events WHERE archived=0 AND created_at>=?"
            ") AS recent "
            f"ORDER BY {recent_order} LIMIT 16", (cutoff, cutoff, cutoff, cutoff)
        ).fetchall()
        for row in recent_rows:
            if explicit_types and row["source"] not in {SEARCH_TYPES[k][0] for k in searchable_types}:
                continue
            item = _resolve(db, row["source"], row["id"], row["title"], row["content"])
            key = (item["type"], item["id"]) if item else None
            if item and key not in seen and total < max_characters:
                selected.append(item)
                seen.add(key)
                total += len(item["snippet"])

    if not explicit_types and ("tomorrow" in lower_query or "this week" in lower_query or "next week" in lower_query):
        today = date.today()
        start = today + timedelta(days=1) if "tomorrow" in lower_query else today
        span = 1 if "tomorrow" in lower_query else (14 if "next week" in lower_query else 7)
        end = start + timedelta(days=span)
        date_from, date_to = start.isoformat(), end.isoformat()
        rows = db.execute(
            "SELECT 'event' AS source,id,title,description AS content,start_at AS updated_at FROM events WHERE archived=0 AND start_at>=? AND start_at<? "
            "ORDER BY updated_at LIMIT 30", (date_from, date_to)
        ).fetchall()
        for row in rows:
            item = _resolve(db, row["source"], row["id"], row["title"], row["content"])
            key = (item["type"], item["id"]) if item else None
            if item and key not in seen and total < max_characters:
                selected.append(item)
                seen.add(key)
                total += len(item["snippet"])
        task_rows = db.execute("SELECT id,title,notes,created_at FROM tasks WHERE archived=0 AND status='pending' AND due_date>=? AND due_date<? ORDER BY due_date,due_time LIMIT 30", (date_from, date_to)).fetchall()
        for row in task_rows:
            item = _resolve(db, "task", row["id"], row["title"], row["notes"])
            key = ("task", item["id"])
            if key not in seen and total < max_characters:
                selected.append(item); seen.add(key); total += len(item["snippet"])

    if (not explicit_types or "documents" in explicit_types) and ("unfinished" in lower_query or "incomplete document" in lower_query):
        rows = db.execute(
            "SELECT id,title,substr(content,1,1200),updated_at FROM documents WHERE lower(title || ' ' || content) LIKE '%unfinished%' "
            "OR lower(title || ' ' || content) LIKE '%incomplete%' OR lower(content) LIKE '%todo%' "
            "OR lower(content) LIKE '%draft%' ORDER BY updated_at DESC LIMIT 8"
        ).fetchall()
        for row in rows:
            item = _resolve(db, "document", row["id"], row["title"], row["content"])
            key = ("document", item["id"])
            if key not in seen and total < max_characters:
                selected.append(item)
                seen.add(key)
                total += len(item["snippet"])
    bounded, remaining = [], max_characters
    for item in selected:
        if remaining <= 0 or len(bounded) >= max_items:
            break
        snippet = item["snippet"][:remaining]
        if snippet:
            bounded.append({**item, "snippet": snippet})
            remaining -= len(snippet)
    return bounded


def _has_fts(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_fts'").fetchone())
