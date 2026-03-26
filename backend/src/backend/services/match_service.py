"""
Match Service - Business logic for trip matching and compatibility scoring.

This service provides a flexible and extensible framework for matching trips.

Core concepts:
- Candidate retrieval: narrow the universe of potential matches cheaply (SQL)
- Scoring: compute component scores and combine via weights
- Ranking: order candidates for presentation (score + recency + diversity, etc.)
- Persistence: store Match rows idempotently
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import List, Tuple, Optional, Iterable
from uuid import UUID

from sqlalchemy import select, and_, or_
from sqlalchemy.orm import Session, selectinload

from backend.models.match import Match, MatchStatus
from backend.models.trip import Trip, TripStatus


@dataclass(frozen=True)
class MatchWeights:
	overlap: float = 0.30
	interest: float = 0.40
	budget: float = 0.30

	def normalized(self) -> "MatchWeights":
		s = float(self.overlap + self.interest + self.budget)
		if s <= 0:
			return MatchWeights()
		return MatchWeights(self.overlap / s, self.interest / s, self.budget / s)


@dataclass(frozen=True)
class MatchComponentScores:
	overlap: float
	interest: float
	budget: float

	def as_dict(self) -> dict[str, float]:
		return {"overlap": self.overlap, "interest": self.interest, "budget": self.budget}


@dataclass(frozen=True)
class MatchScoreResult:
	total: float
	components: MatchComponentScores
	weights: MatchWeights


@dataclass(frozen=True)
class RankedCandidate:
	other_trip: Trip
	match_start: date
	match_end: date
	score: MatchScoreResult
	rank_score: float


class MatchService:
	"""
	Service for calculating and managing trip matches.
	
	This service encapsulates all matching logic, making it easy to:
	- Add new matching criteria
	- Adjust scoring algorithms
	- Test matching logic independently
	- Maintain clean separation of concerns
	"""
	
	@staticmethod
	def calculate_matches_for_trip(trip: Trip, db: Session) -> int:
		"""
		Calculate and store all potential matches for a given trip.
		
		Args:
			trip: The trip to find matches for
			db: Database session
			
		Returns:
			Number of new matches created
			
		Note:
			This method is idempotent - running it multiple times won't create duplicates.
		"""
		if not MatchService._is_matchable(trip):
			return 0
		
		potential_matches = MatchService._find_potential_matches(trip, db)
		matches_created = 0
		
		for other_trip in potential_matches:
			if MatchService._should_match(trip, other_trip):
				if MatchService._create_match_if_not_exists(trip, other_trip, db):
					matches_created += 1
		
		if matches_created > 0:
			db.flush()
		
		return matches_created
	
	@staticmethod
	def delete_matches_for_trip(trip_id: UUID, db: Session) -> int:
		"""
		Delete all matches related to a specific trip.
		
		Args:
			trip_id: UUID of the trip
			db: Database session
			
		Returns:
			Number of matches deleted
		"""
		related_matches = db.execute(
			select(Match).where(
				(Match.trip_a_id == trip_id) | (Match.trip_b_id == trip_id)
			)
		).scalars().all()
		
		count = len(related_matches)
		for match in related_matches:
			db.delete(match)
		
		return count
	
	# ==================== Matching Rules ====================
	
	@staticmethod
	def _is_matchable(trip: Trip) -> bool:
		"""
		Check if a trip is eligible for matching.
		
		Current rules:
		- Must have a user
		- Must have a location
		- Must have valid dates
		- Must be in PLANNED status
		
		EXTENSIBILITY: Add new eligibility criteria here
		"""
		if not trip.user or not trip.location_id:
			return False
		
		if not trip.start_date or not trip.end_date:
			return False
		
		# Only match PLANNED trips (users looking for travel companions)
		if trip.status != TripStatus.PLANNED:
			return False
		
		return True
	
	@staticmethod
	def _find_potential_matches(trip: Trip, db: Session) -> List[Trip]:
		"""
		Find all trips that could potentially match with the given trip.
		
		Current criteria:
		- Same location (destination)
		- PLANNED status
		- Different from the input trip
		
		EXTENSIBILITY: Adjust the query to pre-filter candidates
		(e.g., by date range, region, tags, etc.)
		"""
		# Baseline prefilter (cheap SQL): same location + PLANNED + not self + date overlap
		# Date overlap in SQL reduces candidate set size significantly at scale.
		base_filters = [
			Trip.location_id == trip.location_id,
			Trip.status == TripStatus.PLANNED,
			Trip.id != trip.id,
			Trip.start_date.is_not(None),
			Trip.end_date.is_not(None),
			Trip.start_date <= trip.end_date,
			Trip.end_date >= trip.start_date,
		]

		# Optional budget prefilter: if budgets exist, keep candidates in a loose band.
		# This is a scalability optimization; final compatibility is computed in scoring.
		if trip.budget is not None and trip.budget > 0:
			lo = trip.budget * 0.5
			hi = trip.budget * 1.5
			base_filters.append(or_(Trip.budget.is_(None), and_(Trip.budget >= lo, Trip.budget <= hi)))

		potential_matches = (
			db.execute(select(Trip).where(*base_filters).options(selectinload(Trip.user)))
			.scalars()
			.all()
		)
		
		return potential_matches
	
	@staticmethod
	def _should_match(trip_a: Trip, trip_b: Trip) -> bool:
		"""
		Determine if two trips should be matched.
		
		Current rules:
		1. Different users (can't match with yourself)
		2. Both have valid dates
		3. Time periods overlap
		
		EXTENSIBILITY: Add more sophisticated matching rules here, such as:
		- Interest alignment
		- Budget compatibility
		- Travel mode preferences
		- Age group compatibility
		- Language preferences
		"""
		# Rule 1: Must be different users
		if not trip_b.user or trip_b.user.id == trip_a.user.id:
			return False
		
		# Rule 2: Both trips must have valid dates
		if not trip_b.start_date or not trip_b.end_date:
			return False
		
		# Rule 3: Time overlap check
		if not MatchService._has_time_overlap(trip_a, trip_b):
			return False
		
		# EXTENSIBILITY: Add more rules here
		# Example future rules:
		# - if not _interests_compatible(trip_a, trip_b): return False
		# - if not _budget_compatible(trip_a, trip_b): return False
		
		return True
	
	@staticmethod
	def _has_time_overlap(trip_a: Trip, trip_b: Trip) -> bool:
		"""
		Check if two trips have overlapping time periods.
		
		Standard interval overlap formula:
		start1 <= end2 AND start2 <= end1
		"""
		return (
			trip_a.start_date <= trip_b.end_date and
			trip_b.start_date <= trip_a.end_date
		)
	
	@staticmethod
	def _create_match_if_not_exists(trip_a: Trip, trip_b: Trip, db: Session) -> bool:
		"""
		Create a match between two trips if it doesn't already exist.
		
		Returns:
			True if a new match was created, False if it already existed
		"""
		# Check if match already exists (in either direction)
		existing_match = db.execute(
			select(Match).where(
				(
					(Match.user_a_id == trip_a.user.id) &
					(Match.user_b_id == trip_b.user.id) &
					(Match.trip_a_id == trip_a.id) &
					(Match.trip_b_id == trip_b.id)
				) |
				(
					(Match.user_a_id == trip_b.user.id) &
					(Match.user_b_id == trip_a.user.id) &
					(Match.trip_a_id == trip_b.id) &
					(Match.trip_b_id == trip_a.id)
				)
			)
		).scalars().first()
		
		if existing_match:
			return False
		
		# Calculate overlap period
		match_start, match_end = MatchService._get_overlap_dates(trip_a, trip_b)
		
		# Calculate compatibility score (with component breakdown)
		score_result = MatchService.calculate_score(trip_a, trip_b)
		
		# Create new match
		new_match = Match(
			user_a_id=trip_a.user.id,
			user_b_id=trip_b.user.id,
			trip_a_id=trip_a.id,
			trip_b_id=trip_b.id,
			location_id=trip_a.location_id,
			match_start=match_start,
			match_end=match_end,
			status=MatchStatus.PENDING,
			score=score_result.total,
		)
		db.add(new_match)
		return True
	
	# ==================== Scoring System ====================
	
	@staticmethod
	def calculate_score(
		trip_a: Trip,
		trip_b: Trip,
		weights: MatchWeights | None = None,
	) -> MatchScoreResult:
		"""
		Calculate a compatibility score for two matched trips.

		Score range: 0.0 (poor match) to 100.0 (perfect match)

		Weighted components:
		  - 30% Overlap score  : how much of trip A's duration overlaps with B
		  - 40% Interest score : graph-powered semantic similarity via Neo4j
		                         (falls back to Jaccard on raw interest lists)
		  - 30% Budget score   : how close the budgets are

		Knowledge Graph integration:
		  The interest score calls compute_graph_score() which traverses
		  shared Interest nodes in Neo4j ([:HAS_INTEREST] relationships),
		  adding a category hierarchy bonus via [:IS_A]->[:InterestCategory].
		  This is the core AtlasAI-style graph reasoning step.
		"""
		w = (weights or MatchWeights()).normalized()

		components = MatchComponentScores(
			overlap=MatchService._calculate_overlap_score(trip_a, trip_b),
			interest=MatchService._calculate_interest_score(trip_a, trip_b),
			budget=MatchService._calculate_budget_score(trip_a, trip_b),
		)

		total = (
			components.overlap * w.overlap +
			components.interest * w.interest +
			components.budget * w.budget
		)
		total = round(min(max(total, 0.0), 100.0), 2)
		return MatchScoreResult(total=total, components=components, weights=w)

	@staticmethod
	def rank_candidates(
		trip: Trip,
		candidates: Iterable[Trip],
		weights: MatchWeights | None = None,
		now: datetime | None = None,
	) -> list[RankedCandidate]:
		"""
		Compute scores and apply a simple ranking layer.

		Ranking (v1):
		- Primary: score.total
		- Secondary: light recency boost for newly-created trips (if available)

		This is intentionally simple; we’ll extend with diversity/personalization.
		"""
		if now is None:
			now = datetime.utcnow()

		ranked: list[RankedCandidate] = []
		for other in candidates:
			if not MatchService._should_match(trip, other):
				continue
			match_start, match_end = MatchService._get_overlap_dates(trip, other)
			score = MatchService.calculate_score(trip, other, weights=weights)

			# Recency boost: if Trip has a created_at field, use it; otherwise 0.
			recency_boost = 0.0
			created_at = getattr(other, "created_at", None)
			if isinstance(created_at, datetime):
				age_days = max(0.0, (now - created_at).total_seconds() / 86400.0)
				# 0..5 points, decays over ~14 days
				recency_boost = max(0.0, 5.0 * (1.0 - min(age_days / 14.0, 1.0)))

			rank_score = score.total + recency_boost
			ranked.append(
				RankedCandidate(
					other_trip=other,
					match_start=match_start,
					match_end=match_end,
					score=score,
					rank_score=round(rank_score, 2),
				)
			)

		ranked.sort(key=lambda c: (c.rank_score, c.score.total), reverse=True)
		return ranked

	@staticmethod
	def _calculate_overlap_score(trip_a: Trip, trip_b: Trip) -> float:
		"""
		Score based on percentage of trip A's duration that overlaps with trip B.
		More overlap = higher score. Full overlap = 100.
		"""
		match_start, match_end = MatchService._get_overlap_dates(trip_a, trip_b)
		overlap_days = (match_end - match_start).days + 1
		trip_a_days = (trip_a.end_date - trip_a.start_date).days + 1
		if trip_a_days == 0:
			return 50.0
		ratio = overlap_days / trip_a_days
		return min(ratio * 100.0, 100.0)

	@staticmethod
	def _calculate_interest_score(trip_a: Trip, trip_b: Trip) -> float:
		"""
		Semantic interest similarity score (0-100).

		Primary: Neo4j Cypher traversal over shared Interest nodes (with Redis cache).
		Secondary: Embedding-based score from GraphEmbedder (Node2Vec-style).
		Fallback: Jaccard index on raw interest lists.

		Failure handling: If Neo4j is unavailable, uses embeddings or Jaccard.
		"""
		import logging
		logger = logging.getLogger(__name__)

		# Primary: Neo4j graph score (skip if driver unavailable)
		from backend.graph.graph_client import get_graph_driver
		if get_graph_driver() is not None:
			try:
				from backend.graph import knowledge_graph
				graph_score = knowledge_graph.compute_graph_score_cached(trip_a.id, trip_b.id)
				if graph_score is not None:
					return graph_score
			except Exception as e:
				logger.warning("Neo4j graph scoring failed, trying embeddings fallback: %s", e)

		# Secondary: Embedding-based scoring (if trained)
		try:
			from backend.graph import graph_embedder
			embedder = graph_embedder.get_embedder()
			if embedder._vocab:
				emb_score = embedder.score_interest_lists(
					trip_a.interests or [],
					trip_b.interests or [],
				)
				return emb_score
		except Exception:
			pass

		# Fallback: Jaccard on raw interest lists
		logger.debug("Using Jaccard interest fallback (Neo4j unavailable or embeddings untrained)")
		interests_a = set(trip_a.interests or [])
		interests_b = set(trip_b.interests or [])
		if not interests_a or not interests_b:
			return 50.0
		intersection = len(interests_a & interests_b)
		union = len(interests_a | interests_b)
		return (intersection / union) * 100.0 if union > 0 else 50.0

	@staticmethod
	def _calculate_budget_score(trip_a: Trip, trip_b: Trip) -> float:
		"""
		Score based on budget proximity. Identical budgets = 100.
		No budget specified = neutral 50.
		"""
		if not trip_a.budget or not trip_b.budget:
			return 50.0
		budget_diff = abs(trip_a.budget - trip_b.budget)
		max_budget = max(trip_a.budget, trip_b.budget)
		if max_budget == 0:
			return 100.0
		similarity = 1.0 - (budget_diff / max_budget)
		return max(similarity * 100.0, 0.0)

	
	# ==================== Helper Methods ====================
	
	@staticmethod
	def _get_overlap_dates(trip_a: Trip, trip_b: Trip) -> Tuple[date, date]:
		"""
		Calculate the exact overlapping date range between two trips.
		
		Returns:
			(overlap_start, overlap_end) as a tuple
		"""
		match_start = max(trip_a.start_date, trip_b.start_date)
		match_end = min(trip_a.end_date, trip_b.end_date)
		return match_start, match_end


# ==================== Future Extensions ====================

"""
EXTENSIBILITY EXAMPLES:

1. Interest-based scoring:
   @staticmethod
   def _calculate_interest_score(trip_a: Trip, trip_b: Trip) -> float:
       interests_a = set(trip_a.interests or [])
       interests_b = set(trip_b.interests or [])
       if not interests_a or not interests_b:
           return 50.0
       intersection = len(interests_a & interests_b)
       union = len(interests_a | interests_b)
       jaccard_index = intersection / union if union > 0 else 0
       return jaccard_index * 100.0

2. Budget compatibility:
   @staticmethod
   def _calculate_budget_score(trip_a: Trip, trip_b: Trip) -> float:
       if not trip_a.budget or not trip_b.budget:
           return 50.0
       budget_diff = abs(trip_a.budget - trip_b.budget)
       max_budget = max(trip_a.budget, trip_b.budget)
       similarity = 1 - (budget_diff / max_budget)
       return similarity * 100.0

3. Overlap duration scoring:
   @staticmethod
   def _calculate_overlap_score(trip_a: Trip, trip_b: Trip) -> float:
       overlap_days = (_get_overlap_dates(trip_a, trip_b)[1] - 
                      _get_overlap_dates(trip_a, trip_b)[0]).days + 1
       trip_a_days = (trip_a.end_date - trip_a.start_date).days + 1
       overlap_ratio = overlap_days / trip_a_days
       return overlap_ratio * 100.0

4. Custom matching strategies:
   class MatchStrategy(ABC):
       @abstractmethod
       def should_match(self, trip_a: Trip, trip_b: Trip) -> bool:
           pass
       
       @abstractmethod
       def calculate_score(self, trip_a: Trip, trip_b: Trip) -> float:
           pass
   
   class AdventureMatchStrategy(MatchStrategy):
       # Match based on adventure level, outdoor activities, etc.
       pass
   
   class BudgetMatchStrategy(MatchStrategy):
       # Match based primarily on budget compatibility
       pass
"""
