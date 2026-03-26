from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Float, ForeignKey, Integer, text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.models.Base import Base
from backend.services.match_service import MatchWeights


class UserMatchWeights(Base):
	__tablename__ = "user_match_weights"

	user_id: Mapped[UUID] = mapped_column(
		PGUUID(as_uuid=True),
		ForeignKey("users.id"),
		primary_key=True,
	)
	overlap_w: Mapped[float] = mapped_column(Float, nullable=False, default=0.30)
	interest_w: Mapped[float] = mapped_column(Float, nullable=False, default=0.40)
	budget_w: Mapped[float] = mapped_column(Float, nullable=False, default=0.30)

	# simple bookkeeping
	updates: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))


def get_user_weights(db: Session, user_id: UUID) -> MatchWeights:
	row = db.get(UserMatchWeights, user_id)
	if not row:
		return MatchWeights()
	return MatchWeights(overlap=row.overlap_w, interest=row.interest_w, budget=row.budget_w).normalized()


def update_user_weights(
	db: Session,
	*,
	user_id: UUID,
	accepted: bool,
	overlap_score: float,
	interest_score: float,
	budget_score: float,
) -> MatchWeights:
	"""
	Online heuristic: nudge weights toward components that correlate with accepts.

	- If accepted: increase weight on the strongest component for that match.
	- If rejected: decrease weight on the strongest component for that match.
	- Clamp weights, renormalize.

	This is intentionally simple and stable (good for v1); later can be replaced by
	logistic regression / bandits.
	"""
	row = db.get(UserMatchWeights, user_id)
	if not row:
		row = UserMatchWeights(user_id=user_id)
		db.add(row)
		db.flush()

	# pick strongest component for this feedback event
	comps = {"overlap_w": overlap_score, "interest_w": interest_score, "budget_w": budget_score}
	target_col = max(comps.items(), key=lambda kv: kv[1])[0]

	step = 0.03 if accepted else -0.03

	# apply update
	setattr(row, target_col, float(getattr(row, target_col)) + step)

	# clamp and renormalize (keep in [0.1, 0.8])
	row.overlap_w = min(max(row.overlap_w, 0.10), 0.80)
	row.interest_w = min(max(row.interest_w, 0.10), 0.80)
	row.budget_w = min(max(row.budget_w, 0.10), 0.80)
	s = row.overlap_w + row.interest_w + row.budget_w
	if s <= 0:
		row.overlap_w, row.interest_w, row.budget_w = 0.30, 0.40, 0.30
	else:
		row.overlap_w /= s
		row.interest_w /= s
		row.budget_w /= s

	row.updates = int(row.updates or 0) + 1
	db.flush()
	return MatchWeights(overlap=row.overlap_w, interest=row.interest_w, budget=row.budget_w)

