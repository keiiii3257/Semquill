import re
from pathlib import Path

import pytest
from sqlalchemy import Table

from semquill.config import Settings
from semquill.db.models import Profile
from semquill.db.session import Database


def test_profile_model_metadata() -> None:
    table = Profile.__table__

    assert isinstance(table, Table)

    assert table.name == "profiles"
    assert table.schema == "public"

    assert set(table.columns.keys()) == {
        "id",
        "display_name",
        "timezone",
        "preferences",
        "ai_consent_at",
        "created_at",
        "updated_at",
    }

    foreign_key = next(iter(table.foreign_keys))

    assert foreign_key.target_fullname == "auth.users.id"
    assert foreign_key.ondelete == "CASCADE"


@pytest.mark.anyio
async def test_transaction_requires_authenticated_user(
    settings: Settings,
) -> None:
    database = Database(settings)

    try:
        with pytest.raises(
            ValueError,
            match="authenticated user UUID",
        ):
            async with database.user_transaction(None):
                pytest.fail("A session must not be available without identity")
    finally:
        await database.close()


def test_no_session_level_user_identity_settings() -> None:
    source_root = Path(__file__).resolve().parents[2] / "src" / "semquill"

    forbidden_patterns = [
        re.compile(
            r"\bSET\s+(?:SESSION\s+)?app\.user_id\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"""set_config\s*\(\s*['"]app\.user_id['"]"""
            r"\s*,[^,]+,\s*false\b",
            re.IGNORECASE,
        ),
    ]

    violations: list[str] = []

    for path in source_root.rglob("*.py"):
        source = path.read_text(encoding="utf-8")

        for pattern in forbidden_patterns:
            if pattern.search(source):
                violations.append(str(path.relative_to(source_root)))

    assert not violations, f"Session-level identity settings detected: {violations}"
