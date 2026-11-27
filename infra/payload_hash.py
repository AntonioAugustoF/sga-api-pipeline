"""Canonical form of a raw record, shared by every writer of the BigQuery raw layer.

The live writer hashes the dict the API returned; the backfill hashes the dict
decoded from Postgres JSONB. Both go through json.loads-equivalent Python
values, so the same record yields the same text and hash on either path.
"""

import hashlib
import json


def canonical_json(record: dict) -> str:
    """The exact text stored in payloads.payload and hashed into payload_hash."""
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def canonicalize(record: dict) -> tuple[str, str]:
    """Returns (payload_hash, payload): the sha256 hex of the canonical text, and the text."""
    payload = canonical_json(record)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest(), payload
