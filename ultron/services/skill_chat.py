"""Manage skills from Chat without relying on the model to call a tool."""

import json
import re
import sqlite3

from . import skills

ASK = "What should the new skill do?"
_VERBS = {
    "create": r"create|make|add|build|save|set ?up|want|need|new|buat(?:kan)?|bikin(?:kan)?|tambah(?:kan)?",
    "delete": r"delete|remove|hapus",
    "disable": r"disable|deactivate|turn(?=.*\boff\b)|nonaktifkan|matikan",
    "enable": r"enable|activate|turn(?=.*\bon\b)|aktifkan",
    "update": r"edit|update|change|modify|rename|ubah|ganti",
}
_NEW = re.compile(
    rf"\b(?:{_VERBS['create']})\b(?:\s+(?:me|us|a|an|the|new|another|custom|reusable|sebuah))*\s+"
    r"(?:(?!task|note|doc|event|reminder|project|report)[\w/-]+\s+){0,2}?(?:skill|slash command)\b", re.I)
_CLAIM = re.compile(
    r"\bi(?:'|’)?(?:ve| have)?\s+(?:now\s+|already\s+|successfully\s+)?(?:created|saved|added|updated|deleted|removed|enabled|disabled)\b"
    r"|\bskill\b[^.\n]{0,80}\b(?:has been|was|is now)\s+(?:successfully\s+)?(?:created|saved|added|updated|deleted|removed|enabled|disabled)", re.I)


def false_claim(db, reply):
    """Replacement for a reply that claims a skill change that never happened."""
    if not _CLAIM.search(reply):
        return None
    saved = ", ".join(f"/{item['command']}" for item in skills.list_skills(db)) or "none"
    return (f"I didn't change any skill just now. Saved skills: {saved}. "
            "To make one, say “create a skill that …” or use the Skills tab.")


def _json(text):
    try:
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except ValueError:
        return {}
    return {k: v.strip() for k, v in data.items()
            if k in skills.LIMITS and isinstance(v, str) and v.strip()} if isinstance(data, dict) else {}


def _explicit(text):
    """Name and command the user spelled out."""
    found = {}
    name = re.search(r"\b(?:called|named|bernama)\s+[\"'“]?([\w -]{1,40}?)[\"'”]?"
                     r"(?=\s+(?:that|which|to|who|with|for|yang|untuk)\b|\s*[.,:!?\n\"'”]|\s*$)", text, re.I)
    command = re.search(r"(?<!\S)/([A-Za-z0-9][\w-]{0,31})(?![\w/])", text)
    if name:
        found["name"] = name.group(1).strip()
    if command:
        found["command"] = command.group(1).lower()
    return found


def _create(db, request, ask):
    given = _explicit(request)
    purpose = _NEW.sub(" ", request)
    purpose = re.sub(r"\b(?:called|named)\s+\S+|(?<!\S)/\S+|\b(?:please|can|could|you|i|for me)\b", " ", purpose, flags=re.I)
    if len(re.findall(r"\w+", purpose)) < 2:
        return ASK
    draft = _json(ask(
        "Turn the request into a reusable skill. Reply with only JSON with the keys "
        '"name", "command", "description", "instructions". "instructions" tells an assistant how to do the task.',
        request))
    draft.update(given)
    words = re.findall(r"[A-Za-z0-9]+", re.sub(r"\b(?:that|which|to|for|a|an|the)\b", " ", purpose, flags=re.I))
    draft["name"] = (draft.get("name") or given.get("command") or " ".join(words[:3]).title() or "Skill")[:80]
    draft["instructions"] = (draft.get("instructions") or request)[:8000]
    draft["description"] = draft.get("description", "")[:300]
    base = re.sub(r"[^a-z0-9_-]+", "-", (draft.get("command") or draft["name"]).lower()).strip("-_")[:28] or "skill"
    taken = {item["command"] for item in skills.list_skills(db)}
    if "command" not in given:
        base = next(c for c in [base, *(f"{base}-{n}" for n in range(2, 999))] if c not in taken)
    draft["command"] = base
    skill = skills.create_skill(db, draft)
    return f"Saved the skill **{skill['name']}**. Run it with `/{skill['command']}`.\n\nInstructions:\n\n{skill['instructions']}"


def handle(database_path, text, previous_user, previous_reply, ask):
    """Return the reply for a skill management request, or None for anything else."""
    lowered = (text or "").strip().casefold()
    pending = previous_reply == ASK
    if not pending and re.match(r"(?:how|what|why|when|where|should|bagaimana|apa|cara)\b", lowered):
        return None
    action = "create" if pending or _NEW.search(lowered) else next((
        name for name, verbs in _VERBS.items() if name != "create" and re.search(
            rf"\b(?:{verbs})\b(?:[^.?!\n]{{0,60}}?\bskills?\b|(?:\s+(?:on|off|the|my))*\s+/[\w-]+(?![\w/]))", lowered)), None)
    if action is None:
        return None
    db = sqlite3.connect(database_path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        if action == "create":
            if pending and lowered in ("cancel", "never mind", "no", "batal"):
                return "Okay, no skill was created."
            reply = _create(db, f"{previous_user}: {text}" if pending else text, ask)
        else:
            saved = skills.list_skills(db)
            targets = [s for s in saved if any(
                re.search(rf"(?<![\w-]){re.escape(key.casefold())}(?![\w-])", lowered)
                for key in (s["command"], s["name"]))]
            if len(targets) != 1:
                listed = ", ".join(f"/{s['command']}" for s in saved) or "none"
                return f"Nothing was changed. Name one skill in your request. Saved skills: {listed}."
            skill = targets[0]
            if action == "delete":
                skills.delete_skill(db, skill["id"])
                reply = f"Deleted the skill **{skill['name']}** (`/{skill['command']}`)."
            elif action in ("enable", "disable"):
                skills.update_skill(db, skill["id"], {"enabled": action == "enable"})
                reply = f"{action.title()}d `/{skill['command']}`."
            else:
                current = {key: skill[key] for key in skills.LIMITS}
                draft = _json(ask(
                    "Edit this skill as requested. Reply with only JSON holding just the changed keys.\n"
                    + json.dumps(current), text))
                changes = {k: v for k, v in draft.items() if v != current[k]}
                if not changes:
                    changes = {"instructions": f"{skill['instructions']}\n{text}"}
                skill = skills.update_skill(db, skill["id"], changes)
                reply = f"Updated `/{skill['command']}`.\n\nInstructions:\n\n{skill['instructions']}"
        db.commit()
        return reply
    except skills.SkillError as error:
        return f"Nothing was saved: {error}"
    finally:
        db.close()
