import hashlib
import secrets
from datetime import datetime, timezone


def generate_vote_hash(candidate_id: int, constituency: str, timestamp: str | None = None) -> tuple[str, str]:
    """Return (vote_hash, timestamp). Hash does not reveal voter identity."""
    vote_timestamp = timestamp or datetime.now(timezone.utc).isoformat(timespec="seconds")
    nonce = secrets.token_hex(16)
    raw = f"{candidate_id}|{constituency}|{vote_timestamp}|{nonce}"
    vote_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return vote_hash, vote_timestamp