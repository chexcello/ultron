"""Custom skills: saved instructions activated by a slash command."""

import re
import sqlite3

from ..helpers import now_str

LIMITS = {"name": 80, "command": 33, "description": 300, "instructions": 8000}
FIELDS = set(LIMITS) | {"enabled"}
_INVOCATION = re.compile(r"^\s*/([A-Za-z0-9][A-Za-z0-9_-]{0,31})(?:(?:\s+|\s*[:,]\s*)([\s\S]*))?$")


class SkillError(ValueError):
    pass


def _clean(data):
    values = {}
    for key, maximum in LIMITS.items():
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, str):
            raise SkillError(f"{key.title()} must be text.")
        value = value.strip()
        if len(value) > maximum:
            raise SkillError(f"{key.title()} must be {maximum} characters or less.")
        if not value and key != "description":
            raise SkillError(f"{key.title()} is required.")
        values[key] = value
    if "command" in values:
        values["command"] = values["command"].lstrip("/").lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", values["command"]):
            raise SkillError("Commands use up to 32 letters, numbers, - or _ (no spaces).")
    if "enabled" in data:
        flag = str(data["enabled"]).lower()
        if flag not in ("0", "1", "true", "false"):
            raise SkillError("Enabled must be true or false.")
        values["enabled"] = int(flag in ("1", "true"))
    return values


def list_skills(db):
    return [dict(row) for row in db.execute("SELECT * FROM skills ORDER BY command")]


def find_skill(db, reference):
    """Look up one skill by slash command, then name, then id."""
    key = str(reference).strip()
    rows = list_skills(db)
    for field, wanted in (("command", key.lstrip("/")), ("name", key), ("id", key)):
        matches = [r for r in rows if str(r[field]).casefold() == wanted.casefold()]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise SkillError("Several skills have that name. Use the slash command.")
    raise SkillError("Skill not found.")


def _write(db, sql, params):
    try:
        return db.execute(sql, params)
    except sqlite3.IntegrityError as error:
        raise SkillError("Another skill already uses that slash command.") from error


def create_skill(db, data):
    data = dict(data)
    if not data.get("command"):
        data["command"] = re.sub(r"[^a-z0-9_-]+", "-", str(data.get("name", "")).lower()).strip("-_")[:32]
    values = _clean(data)
    if "name" not in values or "instructions" not in values:
        raise SkillError("Name and instructions are required.")
    values["created_at"] = values["updated_at"] = now_str()
    cursor = _write(
        db,
        f"INSERT INTO skills ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        list(values.values()),
    )
    return find_by_id(db, cursor.lastrowid)


def find_by_id(db, skill_id):
    row = db.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
    if row is None:
        raise SkillError("Skill not found.")
    return dict(row)


def update_skill(db, skill_id, data):
    values = _clean(data)
    if not values:
        raise SkillError("Nothing to update.")
    find_by_id(db, skill_id)
    values["updated_at"] = now_str()
    assignments = ", ".join(f"{key} = ?" for key in values)
    _write(db, f"UPDATE skills SET {assignments} WHERE id = ?", [*values.values(), skill_id])
    return find_by_id(db, skill_id)


def delete_skill(db, skill_id):
    skill = find_by_id(db, skill_id)
    db.execute("DELETE FROM skills WHERE id = ?", (skill_id,))
    return skill


def parse_invocation(db, text):
    """Return (skill or None, remaining text, command), or None for ordinary messages.

    With no saved skills, "/word text" stays an ordinary message.
    """
    match = _INVOCATION.match(text or "")
    if not match:
        return None
    command, rest = match.group(1).lower(), (match.group(2) or "").strip()
    rows = list_skills(db)
    if not rows and rest:
        return None
    row = next((r for r in rows if r["command"] == command), None) or next(
        (r for r in rows if re.sub(r"[^a-z0-9]", "", r["name"].lower()) == command), None)
    return (row if row and row["enabled"] else None), rest, command
