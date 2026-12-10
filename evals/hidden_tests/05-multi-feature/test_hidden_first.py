"""Hidden acceptance tests for request 05, feature 3 (TinyDB.first)."""
from tinydb import Query, TinyDB
from tinydb.storages import MemoryStorage


def _db_with(*docs):
    db = TinyDB(storage=MemoryStorage)
    db.insert_multiple(docs)
    return db


def test_first_returns_the_earliest_inserted_document():
    db = _db_with({'n': 3}, {'n': 1}, {'n': 2})
    assert db.first() == {'n': 3}


def test_first_on_an_empty_database_returns_none():
    db = TinyDB(storage=MemoryStorage)
    assert db.first() is None
    assert db.first(Query().n == 1) is None


def test_first_with_a_query_returns_the_first_match_in_insertion_order():
    db = _db_with({'n': 1, 'k': 'a'}, {'n': 5, 'k': 'b'}, {'n': 7, 'k': 'c'})
    assert db.first(Query().n > 2) == {'n': 5, 'k': 'b'}
    assert db.first(Query().k == 'c') == {'n': 7, 'k': 'c'}


def test_first_with_a_query_that_matches_nothing_returns_none():
    db = _db_with({'n': 1}, {'n': 2})
    assert db.first(Query().n > 100) is None


def test_first_returns_a_document_with_its_doc_id():
    db = _db_with({'n': 1}, {'n': 2}, {'n': 3})
    doc = db.first(Query().n >= 2)
    assert doc.doc_id == 2
    assert db.first().doc_id == 1


def test_first_only_looks_at_the_default_table():
    db = _db_with({'where': 'default'})
    db.table('other').insert({'where': 'other'})
    assert db.first() == {'where': 'default'}
    assert db.first(Query().where == 'other') is None
