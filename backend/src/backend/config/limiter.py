"""Rate limiting configuration for FastAPI using SlowAPI."""

from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request


def rate_limit_key(request: Request) -> str:
	"""
	Prefer per-user limits when a Bearer JWT is present.

	Using only the client IP (default) makes every browser on the same machine
	(localhost / same NAT) share one bucket, so one user can 429 others and
	authenticated endpoints (e.g. GET /matches/me) look empty on the client.
	"""
	auth = request.headers.get("Authorization")
	if auth and auth.startswith("Bearer "):
		try:
			from backend.auth.jwt import verify_access_token

			token = auth.split(" ", 1)[1].strip()
			payload = verify_access_token(token)
			sub = payload.get("sub")
			if sub:
				return f"user:{sub}"
		except Exception:
			pass
	return f"ip:{get_remote_address(request)}"


limiter = Limiter(key_func=rate_limit_key)
