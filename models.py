"""Shared scan types and helpers."""
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json


@dataclass(frozen=True)
class Material:
    material_id: str
    source: str
    day: str
    subject: str
    title: str
    text: str
    recorded_at: str | None = None


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def text_hash(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def scan_hash(persona: str, prompt: str, materials: list[Material], settings: dict) -> str:
    return text_hash(json_text([persona, text_hash(prompt), settings, [asdict(m) for m in materials]]))
