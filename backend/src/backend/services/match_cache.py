from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from backend.config.redis import get_redis_client

_TTL_SECONDS = 30


def _key_my_matches(
	user_id: UUID,
	status: str | None,
	skip: int,
	limit: int,
	include_comparisons: bool,
) -> str:
	return f"matches:me:{user_id}:{status or 'all'}:{skip}:{limit}:{int(include_comparisons)}"


def get_cached_my_matches(
	user_id: UUID,
	status: str | None,
	skip: int,
	limit: int,
	include_comparisons: bool,
) -> list[dict[str, Any]] | None:
	redis = get_redis_client()
	if not redis:
		return None
	try:
		raw = redis.get(_key_my_matches(user_id, status, skip, limit, include_comparisons))
		if not raw:
			return None
		data = json.loads(raw)
		# Backward-compat: older cache entries may contain enum repr strings
		# like "MatchStatus.PENDING" which break response validation.
		if isinstance(data, list):
			for item in data:
				if not isinstance(item, dict):
					continue
				st = item.get("status")
				if isinstance(st, str) and st.startswith("MatchStatus."):
					item["status"] = st.split(".", 1)[1].lower()
		return data if isinstance(data, list) else None
	except Exception:
		return None


def set_cached_my_matches(
	user_id: UUID,
	status: str | None,
	skip: int,
	limit: int,
	include_comparisons: bool,
	payload: list[dict[str, Any]],
) -> None:
	redis = get_redis_client()
	if not redis:
		return
	try:
		redis.setex(
			_key_my_matches(user_id, status, skip, limit, include_comparisons),
			_TTL_SECONDS,
			json.dumps(payload, default=str),
		)
	except Exception:
		return


def invalidate_user_match_caches(user_id: UUID) -> None:
	redis = get_redis_client()
	if not redis:
		return
	# Best-effort invalidation. We keep TTL short, but deleting keys improves UX
	# (otherwise clients can be stuck with an empty cached list for up to TTL).
	try:
		pattern = f"matches:me:{user_id}:*"
		# scan_iter is incremental; safe for small keyspaces typical in dev/prod.
		keys = list(redis.scan_iter(match=pattern))
		if keys:
			redis.delete(*keys)
	except Exception:
		return

