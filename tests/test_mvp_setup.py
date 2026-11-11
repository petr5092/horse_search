"""Regression checks for the explicitly selected isolated MVP profile."""
import pytest
from app.config import Settings


@pytest.mark.parametrize('source,expected', [
    ('sqlite:////tmp/mvp.db', 'sqlite+aiosqlite:////tmp/mvp.db'),
    ('sqlite+aiosqlite:////tmp/mvp.db', 'sqlite+aiosqlite:////tmp/mvp.db'),
    ('postgresql://user@localhost/mvp', 'postgresql+asyncpg://user@localhost/mvp'),
    ('postgresql+asyncpg://user@localhost/mvp', 'postgresql+asyncpg://user@localhost/mvp'),
])
def test_migration_database_url_normalized_once(source, expected):
    config = Settings(_env_file=None, DATABASE_URL=source, MIGRATION_DATABASE_URL=source)
    assert config.DATABASE_URL == expected
    assert config.MIGRATION_DATABASE_URL == expected
