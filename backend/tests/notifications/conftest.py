"""Fixtures of the stream C notification and task tests: the world with the stream C routers mounted."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from psycopg_pool import ConnectionPool

from tests.markets.world import World
from tests.moderation.support import stream_c_world
from tests.support.testdb import TestDatabase


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from stream_c_world(db, app_pool)
