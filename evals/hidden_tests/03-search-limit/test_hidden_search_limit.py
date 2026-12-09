"""Hidden acceptance tests for request 03 (Table.search limit/skip)."""
import pytest

from tinydb import Query, TinyDB
from tinydb.storages import MemoryStorage


@pytest.fixture
def table():
    db = TinyDB(storage=MemoryStorage)
    t = db.table('items')
    # ten matching documents (kind == 'x') interleaved with non-matching ones
    docs = []
    for i in range(10):
        docs.append({'kind': 'x', 'n': i})
        docs.append({'kind': 'y', 'n': 100 + i})
    t.insert_multiple(docs)
    return t


def _ns(docs):
    return [d['n'] for d in docs]


def test_search_limit_returns_first_matches_in_insertion_order(table):
    q = Query().kind == 'x'
    assert _ns(table.search(q, limit=3)) == [0, 1, 2]
    assert _ns(table.search(q, limit=1)) == [0]


def test_search_skip_omits_leading_matches(table):
    q = Query().kind == 'x'
    assert _ns(table.search(q, skip=7)) == [7, 8, 9]
    assert _ns(table.search(q, skip=0)) == list(range(10))


def test_search_skip_and_limit_combine_as_a_page(table):
    q = Query().kind == 'x'
    assert _ns(table.search(q, skip=2, limit=3)) == [2, 3, 4]
    assert _ns(table.search(q, limit=4, skip=8)) == [8, 9]


def test_search_limit_and_skip_are_keyword_only(table):
    q = Query().kind == 'x'
    # the keyword form works...
    assert _ns(table.search(q, limit=2)) == [0, 1]
    # ...but positional use of the new arguments is rejected
    with pytest.raises(TypeError):
        table.search(q, 2)
    with pytest.raises(TypeError):
        table.search(q, 2, 1)


def test_search_skip_beyond_the_end_and_limit_zero_return_empty(table):
    q = Query().kind == 'x'
    assert table.search(q, skip=10) == []
    assert table.search(q, skip=500) == []
    assert table.search(q, skip=3, limit=0) == []
    assert table.search(q, limit=0) == []


def test_search_limit_larger_than_matches_returns_all(table):
    q = Query().kind == 'x'
    assert _ns(table.search(q, limit=1000)) == list(range(10))
    assert _ns(table.search(q, skip=5, limit=1000)) == [5, 6, 7, 8, 9]


def test_unlimited_search_after_limited_search_still_returns_everything(table):
    q = Query().kind == 'x'
    assert _ns(table.search(q, limit=2)) == [0, 1]
    assert _ns(table.search(q)) == list(range(10))

    q2 = Query().kind == 'y'
    assert _ns(table.search(q2, skip=8)) == [108, 109]
    assert _ns(table.search(q2)) == [100 + i for i in range(10)]


def test_limited_search_after_cached_unlimited_search_and_mutation_is_safe(table):
    q = Query().kind == 'x'
    first = table.search(q)
    assert len(first) == 10

    # a cached query can still be paged
    assert _ns(table.search(q, skip=1, limit=2)) == [1, 2]

    # mutating a returned list must not leak into later searches
    page = table.search(q, limit=3)
    page.clear()
    first.clear()
    assert _ns(table.search(q, limit=3)) == [0, 1, 2]
    assert _ns(table.search(q)) == list(range(10))
