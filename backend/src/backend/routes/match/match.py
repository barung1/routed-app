from uuid import UUID
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status, Query, Request
from sqlalchemy import select, and_, or_
from sqlalchemy.orm import Session, selectinload
import logging

from backend.api_models.match import (
	MatchDetailModel,
	MatchExplanation,
	MatchPublicModel,
	MatchUpdateModel,
	UserBasic,
	TripBasic,
	LocationBasic,
)
from backend.auth.jwt import get_current_user_id
from backend.config.db import get_db_session
from backend.models.match import Match, MatchStatus
from backend.models.location import Location
from backend.models.trip import Trip
from backend.models.trip import TripStatus
from backend.models.user import User
from backend.config.limiter import limiter
from backend.services.match_service import MatchService, MatchWeights
from backend.services.match_cache import get_cached_my_matches, set_cached_my_matches, invalidate_user_match_caches
from backend.services.match_feedback import record_match_feedback
from backend.services.adaptive_weights import update_user_weights

router = APIRouter()
logger = logging.getLogger(__name__)


def _get_other_user_id(match: Match, current_user_id: UUID) -> UUID:
	"""Get the other user's ID in a match."""
	if match.user_a_id == current_user_id:
		return match.user_b_id
	else:
		return match.user_a_id


def _get_my_trip_id(match: Match, current_user_id: UUID) -> UUID:
	"""Get current user's trip ID in a match."""
	if match.user_a_id == current_user_id:
		return match.trip_a_id
	else:
		return match.trip_b_id


def _get_other_trip_id(match: Match, current_user_id: UUID) -> UUID:
	"""Get other user's trip ID in a match."""
	if match.user_a_id == current_user_id:
		return match.trip_b_id
	else:
		return match.trip_a_id


def _assert_match_accessibility(match: Match, user_id: UUID) -> None:
	"""Verify that the user is part of this match."""
	if match.user_a_id != user_id and match.user_b_id != user_id:
		raise HTTPException(
			status_code=status.HTTP_403_FORBIDDEN,
			detail="Not authorized to access this match",
		)


def _to_match_detail(match: Match, current_user_id: UUID, db: Session) -> MatchDetailModel:
	"""Convert Match model to MatchDetailModel with current user's perspective."""
	other_user_id = _get_other_user_id(match, current_user_id)
	my_trip_id = _get_my_trip_id(match, current_user_id)
	other_trip_id = _get_other_trip_id(match, current_user_id)
	
	# Get other user
	other_user = db.execute(select(User).where(User.id == other_user_id)).scalars().first()
	if not other_user:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Other user not found",
		)
	
	# Get trips
	my_trip = db.execute(select(Trip).where(Trip.id == my_trip_id)).scalars().first()
	other_trip = db.execute(select(Trip).where(Trip.id == other_trip_id)).scalars().first()
	
	if not my_trip or not other_trip:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Trip not found",
		)
	
	# Get location
	location = db.execute(select(Location).where(Location.id == match.location_id)).scalars().first()
	if not location:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Location not found",
		)

	# Compute explanation (shared interests, overlap, budget)
	explanation = _build_match_explanation(match, my_trip, other_trip)

	return MatchDetailModel(
		id=match.id,
		status=match.status,
		score=match.score,
		matchStart=match.match_start,
		matchEnd=match.match_end,
		createdAt=match.created_at,
		myUserId=current_user_id,
		isUserA=(match.user_a_id == current_user_id),
		myTrip=TripBasic(
			id=my_trip.id,
			locationId=my_trip.location_id,
			startDate=my_trip.start_date,
			endDate=my_trip.end_date,
			fromPlace=my_trip.from_place,
			toPlace=my_trip.to_place,
			budget=my_trip.budget,
			interests=my_trip.interests or [],
		),
		otherUser=UserBasic(
			id=other_user.id,
			username=other_user.username,
			firstName=other_user.first_name,
			lastName=other_user.last_name,
			email=other_user.email,
		),
		otherTrip=TripBasic(
			id=other_trip.id,
			locationId=other_trip.location_id,
			startDate=other_trip.start_date,
			endDate=other_trip.end_date,
			fromPlace=other_trip.from_place,
			toPlace=other_trip.to_place,
			budget=other_trip.budget,
			interests=other_trip.interests or [],
		),
		location=LocationBasic(
			id=location.id,
			name=location.name,
		),
		explanation=explanation,
	)


def _build_match_explanation(match: Match, my_trip: Trip, other_trip: Trip) -> MatchExplanation:
	"""Build MatchExplanation from match and trip data."""
	overlap_days = (match.match_end - match.match_start).days + 1
	budget_sim = 0.5
	if my_trip.budget is not None and other_trip.budget is not None:
		diff = abs(my_trip.budget - other_trip.budget)
		mx = max(my_trip.budget, other_trip.budget)
		if mx > 0:
			budget_sim = max(0.0, 1.0 - (diff / mx))

	shared_interests: list[str] = []
	try:
		from backend.graph import knowledge_graph
		exp = knowledge_graph.get_match_explanation(match.trip_a_id, match.trip_b_id)
		shared_interests = exp.get("shared_interests") or []
	except Exception:
		pass

	# Component breakdown uses the same scoring as match generation.
	# For now weights are the defaults; later we’ll swap in adaptive weights.
	score_result = MatchService.calculate_score(my_trip, other_trip, weights=MatchWeights())
	components = score_result.components.as_dict()
	weights = {
		"overlap": round(score_result.weights.overlap, 3),
		"interest": round(score_result.weights.interest, 3),
		"budget": round(score_result.weights.budget, 3),
	}

	# Simple, user-readable summary (v1). Later we’ll add “better than others” comparisons.
	top_component = max(components.items(), key=lambda kv: kv[1])[0] if components else None
	why = None
	if top_component == "interest" and shared_interests:
		why = f"Strong interest alignment (e.g., {', '.join(shared_interests[:3])})."
	elif top_component == "overlap":
		why = f"High date overlap ({overlap_days} days)."
	elif top_component == "budget":
		why = "Budgets are similar."

	return MatchExplanation(
		shared_interests=shared_interests,
		overlap_days=overlap_days,
		budget_similarity=round(budget_sim, 2),
		score_components={k: round(v, 2) for k, v in components.items()},
		score_weights=weights,
		why_this_match=why,
	)


@router.get("/", response_model=list[MatchPublicModel])
def list_all_matches(
	skip: int = Query(0, ge=0),
	limit: int = Query(10, ge=1, le=100),
	match_status: Optional[str] = Query(None, alias="status"),
	sort_by: str = Query("created_at", regex="^(created_at|score)$"),
	order: str = Query("desc", regex="^(asc|desc)$"),
	db: Session = Depends(get_db_session),
) -> list[MatchPublicModel]:
	"""
	List all matches with pagination, filtering, and sorting.
	
	Query Parameters:
	- skip: Number of records to skip (default: 0)
	- limit: Number of records to return (default: 10, max: 100)
	- status: Filter by match status (optional)
	- sort_by: Sort by 'created_at' or 'score' (default: created_at)
	- order: Sort order 'asc' or 'desc' (default: desc)
	"""
	try:
		query = select(Match)
		
		# Apply status filter if provided
		if match_status:
			try:
				status_enum = MatchStatus(match_status)
				query = query.where(Match.status == status_enum)
			except ValueError:
				raise HTTPException(
					status_code=status.HTTP_400_BAD_REQUEST,
					detail=f"Invalid status value: {match_status}. Valid values are: {', '.join([s.value for s in MatchStatus])}"
				)
		
		# Apply sorting
		if sort_by == "score":
			sort_column = Match.score
		else:
			sort_column = Match.created_at
		
		if order == "asc":
			query = query.order_by(sort_column.asc())
		else:
			query = query.order_by(sort_column.desc())
		
		# Apply pagination
		query = query.offset(skip).limit(limit)
		
		matches = db.execute(query).scalars().all()
		
		# Convert to response model
		result = []
		for match in matches:
			result.append(MatchPublicModel(
				id=match.id,
				userAId=match.user_a_id,
				userBId=match.user_b_id,
				tripAId=match.trip_a_id,
				tripBId=match.trip_b_id,
				locationId=match.location_id,
				matchStart=match.match_start,
				matchEnd=match.match_end,
				status=match.status,
				score=match.score,
				createdAt=match.created_at,
			))
		
		return result
	
	except HTTPException:
		raise
	except Exception as e:
		raise HTTPException(
			status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
			detail=f"Error fetching matches: {str(e)}"
		)


@router.get("/me", response_model=list[MatchDetailModel])
@limiter.limit("100/minute")
def get_my_matches(
	request: Request,
	user_id: UUID = Depends(get_current_user_id),
	match_status: Optional[str] = Query(None, alias="status"),
	skip: int = Query(0, ge=0),
	limit: int = Query(10, ge=1, le=100),
	include_comparisons: bool = Query(True, alias="includeComparisons"),
	realtime: bool = Query(False, alias="realtime"),
	persist: bool = Query(False, alias="persist"),
	db: Session = Depends(get_db_session),
) -> list[MatchDetailModel]:
	"""
	Get all matches for the current user with optional status filtering.
	
	Query Parameters:
	- status: Filter by match status (optional)
	- skip: Number of records to skip (default: 0)
	- limit: Number of records to return (default: 10, max: 100)
	
	Returns matches where current user is either user_a or user_b.
	"""
	try:
		# Optional: realtime compute (hybrid mode). Useful for new users / dynamic preferences.
		if realtime:
			# Fetch my PLANNED trips with user relationship loaded
			my_trips = db.execute(
				select(Trip)
				.where(Trip.status == TripStatus.PLANNED)
				.options(selectinload(Trip.user))
			).scalars().all()
			my_trips = [t for t in my_trips if t.user and t.user.id == user_id]

			all_details: list[MatchDetailModel] = []
			for trip in my_trips:
				# Candidate retrieval uses SQL prefilters in MatchService
				cands = MatchService._find_potential_matches(trip, db)
				ranked = MatchService.rank_candidates(trip, cands)

				# Optionally persist (idempotent) so future requests are fast
				if persist:
					for rc in ranked:
						MatchService._create_match_if_not_exists(trip, rc.other_trip, db)
					db.commit()

				# Build response models from (possibly existing) matches:
				# easiest: query stored matches for this trip after optional persist
				stored = db.execute(
					select(Match).where(or_(Match.trip_a_id == trip.id, Match.trip_b_id == trip.id))
				).scalars().all()
				for m in stored:
					if user_id not in (m.user_a_id, m.user_b_id):
						continue
					try:
						all_details.append(_to_match_detail(m, user_id, db))
					except HTTPException as ex:
						# Skip stale/broken rows for resilience; do not fail the whole endpoint.
						logger.warning("Skipping invalid match %s for user %s: %s", m.id, user_id, ex.detail)
						continue

			# Sort by score desc and paginate
			all_details.sort(key=lambda d: float(d.score or 0.0), reverse=True)
			details = all_details[skip: skip + limit]

			# Comparisons within this response slice
			if include_comparisons and details:
				sorted_by_score = sorted(details, key=lambda d: float(d.score or 0.0), reverse=True)
				index_by_id = {m.id: i for i, m in enumerate(sorted_by_score)}
				n = len(sorted_by_score)
				for d in details:
					if not d.explanation:
						continue
					i = index_by_id.get(d.id)
					if i is None:
						continue
					percentile = 100 if n == 1 else round(100.0 * (1.0 - (i / (n - 1))), 0)
					base = d.explanation.why_this_match or "Strong overall compatibility."
					d.explanation.why_this_match = f"{base} Ranked top {int(100 - percentile)}% among your current matches." if percentile < 100 else f"{base} Highest-ranked match in this set."

			return details

		cached = get_cached_my_matches(user_id, match_status, skip, limit, include_comparisons)
		if cached is not None:
			# Pydantic will coerce dicts into MatchDetailModel via response_model
			return cached  # type: ignore[return-value]

		query = select(Match).where(
			or_(
				Match.user_a_id == user_id,
				Match.user_b_id == user_id,
			)
		).options(
			selectinload(Match.user_a),
			selectinload(Match.user_b),
			selectinload(Match.trip_a),
			selectinload(Match.trip_b),
		)
		
		# Apply status filter if provided
		if match_status:
			try:
				status_enum = MatchStatus(match_status)
				query = query.where(Match.status == status_enum)
			except ValueError:
				raise HTTPException(
					status_code=status.HTTP_400_BAD_REQUEST,
					detail=f"Invalid status value: {match_status}. Valid values are: {', '.join([s.value for s in MatchStatus])}"
				)
		
		# Apply pagination
		query = query.order_by(Match.created_at.desc()).offset(skip).limit(limit)
		
		matches = db.execute(query).scalars().all()

		details: list[MatchDetailModel] = []
		for match in matches:
			try:
				details.append(_to_match_detail(match, user_id, db))
			except HTTPException as ex:
				# Skip stale/broken rows for resilience; do not fail the whole endpoint.
				logger.warning("Skipping invalid match %s for user %s: %s", match.id, user_id, ex.detail)
				continue

		# Comparative explainability: tell the user why THIS match stands out.
		# We compute rank/percentile within the returned page (limit <= 100).
		if include_comparisons and details:
			sorted_by_score = sorted(details, key=lambda d: float(d.score or 0.0), reverse=True)
			index_by_id = {m.id: i for i, m in enumerate(sorted_by_score)}
			n = len(sorted_by_score)
			for d in details:
				if not d.explanation:
					continue
				i = index_by_id.get(d.id)
				if i is None:
					continue
				# Percentile: top item ~100, bottom ~0 (stable for n=1).
				percentile = 100 if n == 1 else round(100.0 * (1.0 - (i / (n - 1))), 0)
				# Enrich why_this_match with relative positioning.
				base = d.explanation.why_this_match or "Strong overall compatibility."
				d.explanation.why_this_match = f"{base} Ranked top {int(100 - percentile)}% among your current matches." if percentile < 100 else f"{base} Highest-ranked match in this set."
		
		# Cache the response payload (short TTL; invalidated implicitly).
		try:
			# mode="json" ensures enums/dates are serialized to API-safe primitives.
			payload = [d.model_dump(mode="json") for d in details]
			set_cached_my_matches(user_id, match_status, skip, limit, include_comparisons, payload)
		except Exception:
			pass

		return details
	
	except HTTPException:
		raise
	except Exception as e:
		raise HTTPException(
			status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
			detail=f"Error fetching matches: {str(e)}"
		)


@router.get("/{match_id}", response_model=MatchDetailModel)
@limiter.limit("100/minute")
def get_match_by_id(
	request: Request,
	match_id: UUID,
	user_id: UUID = Depends(get_current_user_id),
	db: Session = Depends(get_db_session),
) -> MatchDetailModel:
	"""Get detailed information about a specific match."""
	match = db.execute(
		select(Match).where(Match.id == match_id).options(
			selectinload(Match.user_a),
			selectinload(Match.user_b),
			selectinload(Match.trip_a),
			selectinload(Match.trip_b),
		)
	).scalars().first()
	
	if not match:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Match not found",
		)
	
	_assert_match_accessibility(match, user_id)
	
	return _to_match_detail(match, user_id, db)


@router.put("/{match_id}", response_model=MatchDetailModel)
@limiter.limit("100/minute")
def update_match_status(
	request: Request,
	match_id: UUID,
	update: MatchUpdateModel,
	user_id: UUID = Depends(get_current_user_id),
	db: Session = Depends(get_db_session),
) -> MatchDetailModel:
	"""
	Update match status. Only users involved in the match can update it.
	
	Status Transitions:
	- PENDING → USER_A_ACCEPTED (if user is A) or USER_B_ACCEPTED (if user is B)
	- PENDING → REJECTED (either user)
	- USER_A_ACCEPTED → BOTH_ACCEPTED (if user is B and accepts)
	- USER_B_ACCEPTED → BOTH_ACCEPTED (if user is A and accepts)
	- BOTH_ACCEPTED → REJECTED (either user)
	"""
	match = db.execute(select(Match).where(Match.id == match_id)).scalars().first()
	
	if not match:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Match not found",
		)
	
	_assert_match_accessibility(match, user_id)
	
	# Determine if current user is user_a or user_b
	is_user_a = match.user_a_id == user_id
	
	new_status = update.status
	current_status = match.status
	
	# Validate status transitions
	if new_status == MatchStatus.REJECTED:
		# Anyone can reject at any time
		match.status = MatchStatus.REJECTED
	elif new_status == MatchStatus.USER_A_ACCEPTED:
		# Only user_a can set this status
		if not is_user_a:
			raise HTTPException(
				status_code=status.HTTP_400_BAD_REQUEST,
				detail="Only user A can set USER_A_ACCEPTED status",
			)
		if current_status not in [MatchStatus.PENDING, MatchStatus.USER_B_ACCEPTED]:
			raise HTTPException(
				status_code=status.HTTP_400_BAD_REQUEST,
				detail=f"Cannot transition from {current_status.value} to {new_status.value}",
			)
		# Auto-promote to BOTH_ACCEPTED if the other user already accepted
		if current_status == MatchStatus.USER_B_ACCEPTED:
			match.status = MatchStatus.BOTH_ACCEPTED
		else:
			match.status = MatchStatus.USER_A_ACCEPTED
	elif new_status == MatchStatus.USER_B_ACCEPTED:
		# Only user_b can set this status
		if is_user_a:
			raise HTTPException(
				status_code=status.HTTP_400_BAD_REQUEST,
				detail="Only user B can set USER_B_ACCEPTED status",
			)
		if current_status not in [MatchStatus.PENDING, MatchStatus.USER_A_ACCEPTED]:
			raise HTTPException(
				status_code=status.HTTP_400_BAD_REQUEST,
				detail=f"Cannot transition from {current_status.value} to {new_status.value}",
			)
		# Auto-promote to BOTH_ACCEPTED if the other user already accepted
		if current_status == MatchStatus.USER_A_ACCEPTED:
			match.status = MatchStatus.BOTH_ACCEPTED
		else:
			match.status = MatchStatus.USER_B_ACCEPTED
	elif new_status == MatchStatus.BOTH_ACCEPTED:
		# Transition to BOTH_ACCEPTED only from appropriate states
		if is_user_a:
			if current_status != MatchStatus.USER_B_ACCEPTED:
				raise HTTPException(
					status_code=status.HTTP_400_BAD_REQUEST,
					detail="User A can only set BOTH_ACCEPTED if user B has already accepted",
				)
		else:
			if current_status != MatchStatus.USER_A_ACCEPTED:
				raise HTTPException(
					status_code=status.HTTP_400_BAD_REQUEST,
					detail="User B can only set BOTH_ACCEPTED if user A has already accepted",
				)
		match.status = MatchStatus.BOTH_ACCEPTED
	else:
		raise HTTPException(
			status_code=status.HTTP_400_BAD_REQUEST,
			detail=f"Invalid status transition to {new_status.value}",
		)
	
	db.commit()
	db.refresh(match)

	# Record feedback + adapt weights when user accepts/rejects.
	try:
		# Load trips for feature snapshot
		my_trip_id = _get_my_trip_id(match, user_id)
		other_trip_id = _get_other_trip_id(match, user_id)
		my_trip = db.execute(select(Trip).where(Trip.id == my_trip_id)).scalars().first()
		other_trip = db.execute(select(Trip).where(Trip.id == other_trip_id)).scalars().first()
		if my_trip and other_trip:
			action = "rejected" if match.status == MatchStatus.REJECTED else "accepted" if match.status in (MatchStatus.USER_A_ACCEPTED, MatchStatus.USER_B_ACCEPTED, MatchStatus.BOTH_ACCEPTED) else None
			if action:
				record_match_feedback(db, user_id=user_id, match=match, my_trip=my_trip, other_trip=other_trip, action=action)
				# Update user weights based on the components for this interaction
				score = MatchService.calculate_score(my_trip, other_trip, weights=MatchWeights())
				update_user_weights(
					db,
					user_id=user_id,
					accepted=(action == "accepted"),
					overlap_score=float(score.components.overlap),
					interest_score=float(score.components.interest),
					budget_score=float(score.components.budget),
				)
				db.commit()
	except Exception:
		# Never break status update due to learning subsystem
		db.rollback()

	# Best-effort cache invalidation (TTL is short, but this helps freshness)
	try:
		invalidate_user_match_caches(match.user_a_id)
		invalidate_user_match_caches(match.user_b_id)
	except Exception:
		pass
	
	return _to_match_detail(match, user_id, db)


@router.delete("/{match_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_match(
	match_id: UUID,
	user_id: UUID = Depends(get_current_user_id),
	db: Session = Depends(get_db_session),
) -> None:
	"""
	Delete/ignore a match. Only users involved in the match can delete it.
	"""
	match = db.execute(select(Match).where(Match.id == match_id)).scalars().first()
	
	if not match:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Match not found",
		)
	
	_assert_match_accessibility(match, user_id)
	
	db.delete(match)
	db.commit()
