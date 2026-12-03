"""Read current journals, self reviews and confirmed growth records."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from ..models import Material


def _rows(db, query, args=()):
    try:
        return db.execute(query, args).fetchall()
    except sqlite3.OperationalError:
        return []


def _json(value):
    try:
        obj = json.loads(value)
        return obj if isinstance(obj, dict) else {}
    except (TypeError, ValueError):
        return {}


def collect(path: Path, persona_id: str, days: int, *, single_persona=False, now=None) -> list[Material]:
    local_now = now or datetime.now(timezone.utc).astimezone()
    start = (local_now - timedelta(days=days - 1)).date().isoformat()
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    except sqlite3.OperationalError:
        return []
    with closing(db):
        journals = _rows(db, """
            SELECT entry_key, owner_key, local_date, context_json, content_json, updated_at
            FROM role_journals WHERE kind = 'diary' AND state = 'active' ORDER BY local_date DESC, entry_key
        """)
        roles = {owner: _json(context).get("key", {}).get("owner", {}).get("persona_id")
                 for _, owner, _, context, _, _ in journals}
        for owner, record in _rows(db, "SELECT owner_key, record_json FROM role_growth_items"):
            role = _json(record).get("owner", {}).get("persona_id")
            if role:
                roles.setdefault(owner, role)
        owners = {owner for owner, role in roles.items() if role == persona_id}
        # The default AstrBot persona may use Companion's separate role identifier.
        if not owners and single_persona and len(roles) == 1:
            owners = set(roles)
        materials = []
        for mid, owner, day, _, content, at in journals:
            if owner not in owners or day < start:
                continue
            draft = _json(content).get("draft", {})
            body = draft.get("body") or draft.get("summary") or ""
            if isinstance(body, str) and body.strip():
                materials.append(Material(f"diary:{mid}", "diary", day, "角色的日记", "日记", body, recorded_at=at))
        for owner in sorted(owners):
            for mid, at, kind, observation, action in _rows(db, """
                SELECT item_id, created_at, kind, observation, next_action
                FROM role_self_review_items
                WHERE owner_key = ? AND state IN ('accepted', 'pending') AND substr(created_at,1,10) >= ?
                ORDER BY created_at DESC, item_id
            """, (owner, start)):
                body = "\n".join(part for part in (observation, action) if part)
                if body:
                    materials.append(Material(f"review:{mid}", "review", at[:10], "角色的复盘", kind, body, recorded_at=at))
            for mid, at, record in _rows(db, """
                SELECT growth_id, updated_at, record_json FROM role_growth_items
                WHERE owner_key = ? AND state IN ('active', 'paused', 'completed')
                  AND substr(updated_at,1,10) >= ?
                ORDER BY updated_at DESC, growth_id
            """, (owner, start)):
                item = _json(record)
                title = item.get("title", "成长记录")
                body = "\n".join(s for s in (item.get("description"), item.get("progress_note")) if isinstance(s, str) and s)
                if body:
                    materials.append(Material(f"growth:{mid}", "growth", at[:10], "角色成长条目", title, body, recorded_at=at))
        return materials
