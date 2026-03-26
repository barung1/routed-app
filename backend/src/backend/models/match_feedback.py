from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Float, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.Base import Base


class MatchFeedback(Base):
	"""
	Implicit feedback signal for learning/adaptive scoring.

	We store lightweight features so we can update weights without re-scoring
	historic trips or depending on Neo4j availability at training time.
	"""

	__tablename__ = "match_feedback"

	id: Mapped[UUID] = mapped_column(
		PGUUID(as_uuid=True),
		primary_key=True,
		index=True,
		default=uuid4,
		server_default=text("gen_random_uuid()"),
	)

	user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
	match_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("matches.id"), nullable=False, index=True)

	# action: accepted | rejected
	action: Mapped[str] = mapped_column(String, nullable=False)

	# Feature snapshot at time of feedback (0-100 each)
	overlap_score: Mapped[float] = mapped_column(Float, nullable=False, default=50.0)
	interest_score: Mapped[float] = mapped_column(Float, nullable=False, default=50.0)
	budget_score: Mapped[float] = mapped_column(Float, nullable=False, default=50.0)

	created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=text("CURRENT_TIMESTAMP"))

