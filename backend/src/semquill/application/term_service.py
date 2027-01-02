from datetime import UTC, date, datetime
from functools import lru_cache
from unicodedata import category
from uuid import UUID
from zoneinfo import available_timezones

from semquill.application.term_types import (
    InvalidTermData,
    InvalidTermQuery,
    TermCreate,
    TermData,
    TermHasCourses,
    TermNotFound,
    TermPage,
    TermUpdate,
    TermVersionConflict,
)
from semquill.db.models import Term
from semquill.db.queries.profiles import get_or_create_profile
from semquill.db.queries.terms import (
    TermChanges,
    create_term,
    get_term,
    list_terms,
    term_has_courses,
    update_term,
)
from semquill.db.session import Database
from semquill.domain.term_pagination import (
    InvalidTermCursor,
    TermCursor,
    decode_term_cursor,
    encode_term_cursor,
)


@lru_cache(maxsize=1)
def valid_term_timezone_names() -> frozenset[str]:
    """Return available IANA timezone identifiers."""
    return frozenset(available_timezones())


def normalize_term_name(name: str) -> str:
    """Validate and normalize a term name."""
    if any(category(character) == "Cc" for character in name):
        raise InvalidTermData(
            "name",
            "Term name cannot contain control characters.",
        )

    normalized = name.strip()

    if not 1 <= len(normalized) <= 100:
        raise InvalidTermData(
            "name",
            "Term name must contain between 1 and 100 characters.",
        )

    return normalized


def validate_term_timezone(timezone: str) -> str:
    """Validate an explicitly supplied IANA timezone."""
    if not 1 <= len(timezone) <= 255 or timezone not in valid_term_timezone_names():
        raise InvalidTermData(
            "timezone",
            "Timezone must be a valid IANA timezone identifier.",
        )

    return timezone


def validate_term_dates(
    start_date: date,
    end_date: date,
) -> None:
    """Require the end date to follow the start date."""
    if end_date <= start_date:
        raise InvalidTermData(
            "end_date",
            "End date must be later than start date.",
        )


def to_term_data(term: Term) -> TermData:
    """Convert a database term into application data."""
    return TermData(
        id=term.id,
        name=term.name,
        start_date=term.start_date,
        end_date=term.end_date,
        timezone=term.timezone,
        archived_at=(
            term.archived_at.astimezone(UTC) if term.archived_at is not None else None
        ),
        version=term.version,
        created_at=term.created_at.astimezone(UTC),
        updated_at=term.updated_at.astimezone(UTC),
    )


def check_term_version(
    term: Term,
    expected_version: int | None,
) -> None:
    """Reject a stale version when a precondition is supplied."""
    if expected_version is not None and expected_version != term.version:
        raise TermVersionConflict(
            "The term has been modified.",
        )


def build_term_changes(
    term: Term,
    patch: TermUpdate,
    *,
    now: datetime,
) -> TermChanges:
    """Build changes without modifying the original term."""
    changes: TermChanges = {}

    if "name" in patch:
        name = normalize_term_name(patch["name"])

        if name != term.name:
            changes["name"] = name

    if "timezone" in patch:
        timezone = validate_term_timezone(patch["timezone"])

        if timezone != term.timezone:
            changes["timezone"] = timezone

    start_date = patch.get("start_date", term.start_date)
    end_date = patch.get("end_date", term.end_date)

    validate_term_dates(start_date, end_date)

    if start_date != term.start_date:
        changes["start_date"] = start_date

    if end_date != term.end_date:
        changes["end_date"] = end_date

    if "archived" in patch:
        if patch["archived"] and term.archived_at is None:
            changes["archived_at"] = now

        elif not patch["archived"] and term.archived_at is not None:
            changes["archived_at"] = None

    return changes


class TermService:
    """Coordinate authenticated term management operations."""

    def __init__(self, database: Database) -> None:
        self._database = database

    async def create_term(
        self,
        user_id: UUID,
        data: TermCreate,
    ) -> TermData:
        """Create a term and initialize its owner if necessary."""
        name = normalize_term_name(data.name)

        timezone = validate_term_timezone(data.timezone)

        validate_term_dates(
            data.start_date,
            data.end_date,
        )

        async with self._database.user_transaction(
            user_id,
        ) as session:
            await get_or_create_profile(
                session,
                user_id,
            )

            term = await create_term(
                session,
                user_id,
                name=name,
                start_date=data.start_date,
                end_date=data.end_date,
                timezone=timezone,
            )

            return to_term_data(term)

    async def get_term(
        self,
        user_id: UUID,
        term_id: UUID,
    ) -> TermData:
        """Retrieve an owned, non-deleted term."""
        async with self._database.user_transaction(
            user_id,
        ) as session:
            term = await get_term(
                session,
                user_id,
                term_id,
            )

            if term is None:
                raise TermNotFound()

            return to_term_data(term)

    async def list_terms(
        self,
        user_id: UUID,
        *,
        archived: bool = False,
        limit: int = 50,
        cursor: str | None = None,
    ) -> TermPage:
        """Retrieve one page of the user's terms."""
        if not 1 <= limit <= 200:
            raise InvalidTermQuery(
                "Term limit must be between 1 and 200.",
            )

        boundary: TermCursor | None = None

        if cursor is not None:
            try:
                boundary = decode_term_cursor(
                    cursor,
                    archived=archived,
                )

            except InvalidTermCursor as error:
                raise InvalidTermQuery(
                    "Invalid term cursor.",
                ) from error

        async with self._database.user_transaction(
            user_id,
        ) as session:
            records = await list_terms(
                session,
                user_id,
                archived=archived,
                limit=limit,
                cursor=boundary,
            )

            page = records[:limit]

            next_cursor: str | None = None

            if len(records) > limit:
                last = page[-1]

                next_cursor = encode_term_cursor(
                    TermCursor(
                        created_at=last.created_at,
                        id=last.id,
                        archived=archived,
                    )
                )

            return TermPage(
                data=tuple(to_term_data(term) for term in page),
                next_cursor=next_cursor,
            )

    async def patch_term(
        self,
        user_id: UUID,
        term_id: UUID,
        patch: TermUpdate,
        *,
        expected_version: int | None = None,
    ) -> TermData:
        """Apply a partial update under a database row lock."""
        async with self._database.user_transaction(
            user_id,
        ) as session:
            term = await get_term(
                session,
                user_id,
                term_id,
                for_update=True,
            )

            if term is None:
                raise TermNotFound()

            check_term_version(
                term,
                expected_version,
            )

            changes = build_term_changes(
                term,
                patch,
                now=datetime.now(UTC),
            )

            if changes:
                updated = await update_term(
                    session,
                    user_id,
                    term_id,
                    changes,
                )

                if updated is None:
                    raise RuntimeError(
                        "Term disappeared during update",
                    )

                term = updated

            return to_term_data(term)

    async def delete_term(
        self,
        user_id: UUID,
        term_id: UUID,
        *,
        hard: bool = False,
        expected_version: int | None = None,
    ) -> None:
        """Archive or logically delete an owned term."""
        async with self._database.user_transaction(
            user_id,
        ) as session:
            term = await get_term(
                session,
                user_id,
                term_id,
                for_update=True,
            )

            if term is None:
                raise TermNotFound()

            check_term_version(
                term,
                expected_version,
            )

            changes: TermChanges = {}

            if hard:
                if await term_has_courses(
                    session,
                    user_id,
                    term_id,
                ):
                    raise TermHasCourses(
                        "The term cannot be deleted while it contains courses.",
                    )

                changes["deleted_at"] = datetime.now(UTC)

            elif term.archived_at is None:
                changes["archived_at"] = datetime.now(UTC)

            if changes:
                updated = await update_term(
                    session,
                    user_id,
                    term_id,
                    changes,
                )

                if updated is None:
                    raise RuntimeError(
                        "Term disappeared during deletion",
                    )
