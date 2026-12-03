"""Read the installed Memory Companion SQLite store."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from ..models import Material


SUBJECTS = {
    "bot": "资料主体是角色，仍须辨认内容里每个动作的主语",
    "user": "资料主体是用户，只可用于理解互动或佐证角色的变化",
    "session": "资料主体是这段会话，区分用户与角色",
}


def collect(path: Path, persona_id: str, days: int, *, include_legacy=False, now=None) -> list[Material]:
    start = ((now or datetime.now(timezone.utc).astimezone()) - timedelta(days=days - 1)).date().isoformat()
    query = """
        WITH scoped AS (
            SELECT *, coalesce(nullif(occurred_at, ''), created_at) AS at,
                CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.persona_id') END AS persona
            FROM memories
        )
        SELECT id, memory_type, subject_kind, at, content, evidence, created_at
        FROM scoped
        WHERE substr(at, 1, 10) >= ? AND trim(content) <> ''
            AND validity_status = 'active'
            AND (valid_to IS NULL OR valid_to = '' OR date(valid_to) >= date('now'))
            AND coalesce(review_status, '') NOT IN ('rejected', 'deleted')
            AND coalesce(lifecycle, '') NOT IN ('deleted', 'archived', 'raw_event')
            AND (persona = ? OR (? AND coalesce(persona, '') IN ('', 'legacy')))
        ORDER BY at DESC, id DESC
    """
    rows = []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        for mid, kind, subject, at, content, evidence, created_at in db.execute(query, (start, persona_id, include_legacy)):
            role = SUBJECTS.get(subject, "归属未明确，结合叙述判断主语")
            body = content.strip()
            if isinstance(evidence, str) and evidence.strip() and evidence.strip() not in body:
                body += "\n记忆附带线索：" + evidence.strip()[:240]
            rows.append(Material(f"memory:{mid}", "memory", at[:10], role, kind, body, recorded_at=created_at))
    return rows
