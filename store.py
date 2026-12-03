"""SQLite owned by Persona Evolution."""
from contextlib import contextmanager, closing
import json
from pathlib import Path
import sqlite3

from .evolution.proposer import apply_edit, preview_diff
from .models import json_text, now_utc, text_hash


class Store:
    def __init__(self, path: Path):
        self.path = path
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS scan_watermarks (
                    persona_id TEXT NOT NULL, input_hash TEXT NOT NULL,
                    scanned_at TEXT NOT NULL, counts TEXT NOT NULL, material_cutoff_at TEXT,
                    PRIMARY KEY (persona_id, input_hash)
                );
                CREATE TABLE IF NOT EXISTS candidate_traits (
                    id INTEGER PRIMARY KEY, persona_id TEXT NOT NULL,
                    dimension TEXT NOT NULL, title TEXT NOT NULL, details TEXT NOT NULL,
                    updated_at TEXT NOT NULL, UNIQUE(persona_id, dimension, title)
                );
                CREATE TABLE IF NOT EXISTS proposals (
                    id INTEGER PRIMARY KEY, persona_id TEXT NOT NULL,
                    candidate_id INTEGER NOT NULL, base_persona_hash TEXT NOT NULL,
                    details TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                    decision_note TEXT, created_at TEXT NOT NULL, decided_at TEXT,
                    UNIQUE(persona_id, base_persona_hash, candidate_id)
                );
                CREATE TABLE IF NOT EXISTS persona_snapshots (
                    id INTEGER PRIMARY KEY, persona_id TEXT NOT NULL,
                    proposal_id INTEGER, rollback_of INTEGER,
                    before_prompt TEXT NOT NULL, after_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL, applied_at TEXT
                );
            """)
            if "proposal_ids" not in {column["name"] for column in db.execute("PRAGMA table_info(persona_snapshots)")}:
                db.execute("ALTER TABLE persona_snapshots ADD COLUMN proposal_ids TEXT NOT NULL DEFAULT '[]'")
            if "material_cutoff_at" not in {column["name"] for column in db.execute("PRAGMA table_info(scan_watermarks)")}:
                db.execute("ALTER TABLE scan_watermarks ADD COLUMN material_cutoff_at TEXT")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def last_scan(self, persona_id: str):
        with self.connect() as db:
            return db.execute(
                "SELECT * FROM scan_watermarks WHERE persona_id = ? ORDER BY scanned_at DESC LIMIT 1",
                (persona_id,),
            ).fetchone()

    def scanned(self, persona_id: str, input_hash: str) -> bool:
        with self.connect() as db:
            return db.execute(
                "SELECT 1 FROM scan_watermarks WHERE persona_id = ? AND input_hash = ?",
                (persona_id, input_hash),
            ).fetchone() is not None

    def save_scan(self, persona_id, input_hash, counts, base_hash, traits, proposals, *, material_cutoff_at=None) -> list[int]:
        at = now_utc()
        with self.connect() as db:
            result = db.execute(
                """INSERT OR IGNORE INTO scan_watermarks
                (persona_id, input_hash, scanned_at, counts, material_cutoff_at) VALUES (?, ?, ?, ?, ?)""",
                (persona_id, input_hash, at, json_text(counts), material_cutoff_at),
            )
            if not result.rowcount:
                return []
            candidate_ids = []
            for trait in traits:
                row = db.execute("""
                    INSERT INTO candidate_traits(persona_id, dimension, title, details, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(persona_id, dimension, title) DO UPDATE SET
                        details = excluded.details, updated_at = excluded.updated_at
                    RETURNING id
                """, (persona_id, trait["dimension"], trait["title"], json_text(trait), at)).fetchone()
                candidate_ids.append(row["id"])
            added = []
            for proposal in proposals:
                result = db.execute("""
                    INSERT OR IGNORE INTO proposals(persona_id, candidate_id, base_persona_hash, details, created_at)
                    VALUES (?, ?, ?, ?, ?)
                """, (persona_id, candidate_ids[proposal["trait_index"] - 1], base_hash, json_text(proposal), at))
                if result.rowcount:
                    added.append(result.lastrowid)
            return added

    def candidates(self, persona_id):
        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM candidate_traits WHERE persona_id = ? ORDER BY updated_at DESC, id LIMIT 20
            """, (persona_id,)).fetchall()
        return [dict(row) | json.loads(row["details"]) for row in rows]

    def proposals(self, persona_id):
        with self.connect() as db:
            rows = db.execute("""
                SELECT * FROM proposals WHERE persona_id = ? ORDER BY id DESC LIMIT 20
            """, (persona_id,)).fetchall()
        return [dict(row) | json.loads(row["details"]) for row in rows]

    def proposal(self, persona_id, proposal_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM proposals WHERE persona_id = ? AND id = ?", (persona_id, proposal_id)
            ).fetchone()
        if row is None:
            raise ValueError("找不到这条提案")
        return dict(row) | json.loads(row["details"])

    def reject(self, persona_id, proposal_id, reason):
        with self.connect() as db:
            result = db.execute("""
                UPDATE proposals SET state = 'rejected', decision_note = ?, decided_at = ?
                WHERE persona_id = ? AND id = ? AND state = 'pending'
            """, (reason, now_utc(), persona_id, proposal_id))
            if not result.rowcount:
                raise ValueError("找不到待审提案")

    def backup(self, persona_id, before, after_hash, *, proposal_id=None, proposal_ids=(), rollback_of=None) -> int:
        with self.connect() as db:
            return db.execute("""
                INSERT INTO persona_snapshots(
                    persona_id, proposal_id, proposal_ids, rollback_of, before_prompt, after_hash, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (persona_id, proposal_id, json_text(proposal_ids), rollback_of, before, after_hash, now_utc())).lastrowid

    def batch_snapshot(self, persona_id, proposal_ids):
        with self.connect() as db:
            return db.execute("""
                SELECT * FROM persona_snapshots WHERE persona_id = ? AND proposal_ids = ?
                ORDER BY id DESC LIMIT 1
            """, (persona_id, json_text(proposal_ids))).fetchone()

    def proposal_snapshot(self, persona_id, proposal_id):
        with self.connect() as db:
            return db.execute("""
                SELECT * FROM persona_snapshots
                WHERE persona_id = ? AND (proposal_id = ? OR ? IN (SELECT value FROM json_each(proposal_ids)))
                ORDER BY id DESC LIMIT 1
            """, (persona_id, proposal_id, proposal_id)).fetchone()

    def snapshot(self, persona_id, snapshot_id=None):
        with self.connect() as db:
            return db.execute("""
                SELECT * FROM persona_snapshots WHERE persona_id = ? AND applied_at IS NOT NULL
                    AND (? IS NULL OR id = ?) ORDER BY id DESC LIMIT 1
            """, (persona_id, snapshot_id, snapshot_id)).fetchone()

    def snapshots(self, persona_id):
        with self.connect() as db:
            rows = db.execute("""
                SELECT s.id, s.proposal_id, s.proposal_ids, s.rollback_of, s.applied_at,
                    json_extract(p.details, '$.title') AS proposal_title
                FROM persona_snapshots s LEFT JOIN proposals p
                    ON p.persona_id = s.persona_id AND p.id = s.proposal_id
                WHERE s.persona_id = ? AND s.applied_at IS NOT NULL ORDER BY s.id DESC LIMIT 20
            """, (persona_id,)).fetchall()
            return [dict(row) | {"proposal_ids": json.loads(row["proposal_ids"])} for row in rows]

    def snapshot_detail(self, persona_id, snapshot_id):
        snapshot = self.snapshot(persona_id, snapshot_id)
        if snapshot is None:
            raise ValueError("找不到这条人格快照。")
        before = snapshot["before_prompt"]
        expected_hash = snapshot["after_hash"]
        proposals = []
        proposal_ids = json.loads(snapshot["proposal_ids"])
        if snapshot["proposal_id"] is not None:
            proposal_ids = [snapshot["proposal_id"]]
        after = None
        if proposal_ids:
            try:
                proposals = [self.proposal(persona_id, proposal_id) for proposal_id in proposal_ids]
                after = before
                for proposal in proposals:
                    after = apply_edit(after, proposal)
            except (ValueError, TypeError, KeyError):
                pass
        elif snapshot["rollback_of"] is not None:
            target = self.snapshot(persona_id, snapshot["rollback_of"])
            after = target["before_prompt"] if target is not None else None

        # A later snapshot can also contain the exact prompt produced by this operation.
        if after is None or text_hash(after) != expected_hash:
            with self.connect() as db:
                rows = db.execute("""
                    SELECT before_prompt FROM persona_snapshots
                    WHERE persona_id = ? AND id > ? ORDER BY id
                """, (persona_id, snapshot_id))
                after = next((row["before_prompt"] for row in rows
                              if text_hash(row["before_prompt"]) == expected_hash), None)
        return {
            "id": snapshot_id, "proposal_id": snapshot["proposal_id"], "proposal_ids": proposal_ids,
            "rollback_of": snapshot["rollback_of"], "applied_at": snapshot["applied_at"],
            "proposal_title": proposals[0]["title"] if len(proposals) == 1 else None,
            "reason": proposals[0].get("reason") if len(proposals) == 1 else None,
            "proposal_titles": [proposal["title"] for proposal in proposals],
            "before_prompt": before, "after_prompt": after,
            "diff": preview_diff(before, after) if after is not None else None,
        }

    def finish_write(self, snapshot_id, *, after=None):
        at = now_utc()
        with self.connect() as db:
            snapshot = db.execute("SELECT * FROM persona_snapshots WHERE id = ?", (snapshot_id,)).fetchone()
            db.execute("UPDATE persona_snapshots SET applied_at = ? WHERE id = ?", (at, snapshot_id))
            if snapshot["rollback_of"] is not None:
                # Rolling back an older full snapshot also undoes all later applications.
                db.execute("""
                    UPDATE proposals SET state = 'rolled_back', decided_at = ?
                    WHERE persona_id = ? AND state = 'approved' AND id IN (
                        SELECT s.proposal_id FROM persona_snapshots s
                        WHERE s.persona_id = ? AND s.id >= ? AND s.applied_at IS NOT NULL
                        UNION ALL
                        SELECT member.value FROM persona_snapshots s, json_each(s.proposal_ids) AS member
                        WHERE s.persona_id = ? AND s.id >= ? AND s.applied_at IS NOT NULL
                    )
                """, (at, snapshot["persona_id"], snapshot["persona_id"], snapshot["rollback_of"],
                      snapshot["persona_id"], snapshot["rollback_of"]))
            else:
                proposal_ids = json.loads(snapshot["proposal_ids"]) or [snapshot["proposal_id"]]
                db.executemany("""
                    UPDATE proposals SET state = 'approved', decided_at = ?
                    WHERE persona_id = ? AND id = ? AND state = 'pending'
                """, [(at, snapshot["persona_id"], proposal_id) for proposal_id in proposal_ids])

                self._refresh_pending(db, snapshot, after)

    @staticmethod
    def _refresh_pending(db, snapshot, after):
        """Refresh independent sibling edits after a verified plugin write."""
        persona_id = snapshot["persona_id"]
        before = snapshot["before_prompt"]
        siblings = db.execute("""
            SELECT id, details FROM proposals
            WHERE persona_id = ? AND base_persona_hash = ? AND state = 'pending'
        """, (persona_id, text_hash(before))).fetchall()
        for row in siblings:
            details = json.loads(row["details"])
            excerpt = details["before_excerpt"].strip()
            if excerpt and (before.count(excerpt) == 1) != (after.count(excerpt) == 1):
                continue
            updated = apply_edit(after, details)
            if updated == after:
                continue
            details["diff"] = preview_diff(after, updated)
            db.execute("""
                UPDATE OR IGNORE proposals SET base_persona_hash = ?, details = ?
                WHERE id = ?
            """, (snapshot["after_hash"], json_text(details), row["id"]))
