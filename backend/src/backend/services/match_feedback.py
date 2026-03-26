from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from backend.models.match import Match
from backend.models.match_feedback import MatchFeedback
from backend.models.trip import Trip
from backend.services.match_service import MatchService, MatchWeights


def record_match_feedback(
	db: Session,
	*,
	user_id: UUID,
	match: Match,
	my_trip: Trip,
	other_trip: Trip,
	action: str,
) -> None:
	"""
	Persist an accept/reject feedback event with feature snapshot.
	"""
	score = MatchService.calculate_score(my_trip, other_trip, weights=MatchWeights())
	ev = MatchFeedback(
		user_id=user_id,
		match_id=match.id,
		action=action,
		overlap_score=float(score.components.overlap),
		interest_score=float(score.components.interest),
		budget_score=float(score.components.budget),
	)
	db.add(ev)

