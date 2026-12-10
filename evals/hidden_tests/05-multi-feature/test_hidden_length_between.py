"""Hidden acceptance tests for request 05, feature 1 (Query.length_between)."""
from tinydb import Query, TinyDB
from tinydb.storages import MemoryStorage


def _db_with(*docs):
    db = TinyDB(storage=MemoryStorage)
    db.insert_multiple(docs)
    return db


def test_length_between_matches_strings_in_range():
    db = _db_with({'name': 'ab'}, {'name': 'abc'}, {'name': 'abcdef'}, {'name': 'abcdefghij'})
    result = db.search(Query().name.length_between(3, 8))
    assert [d['name'] for d in result] == ['abc', 'abcdef']


def test_length_between_is_inclusive_on_both_bounds():
    db = _db_with({'v': 'aa'}, {'v': 'aaa'}, {'v': 'aaaa'}, {'v': 'aaaaa'})
    assert [d['v'] for d in db.search(Query().v.length_between(3, 4))] == ['aaa', 'aaaa']
    assert db.search(Query().v.length_between(2, 2)) == [{'v': 'aa'}]


def test_length_between_works_on_lists_tuples_and_dicts():
    db = _db_with({'v': [1]}, {'v': [1, 2]}, {'v': {'a': 1, 'b': 2, 'c': 3}}, {'v': []})
    assert db.count(Query().v.length_between(2, 3)) == 2
    assert db.count(Query().v.length_between(0, 0)) == 1
    assert Query().v.length_between(2, 2)({'v': (1, 2)}) is True


def test_length_between_skips_missing_fields_and_values_without_length():
    db = _db_with({'v': 'abc'}, {'other': 'abc'}, {'v': 12345}, {'v': None})
    assert db.search(Query().v.length_between(0, 100)) == [{'v': 'abc'}]


def test_length_between_with_low_above_high_matches_nothing():
    db = _db_with({'v': 'abc'}, {'v': 'a'})
    assert db.search(Query().v.length_between(5, 1)) == []


def test_length_between_combines_and_negates_and_handles_nested_fields():
    db = _db_with(
        {'name': 'bob', 'profile': {'tags': ['x']}},
        {'name': 'alexander', 'profile': {'tags': ['x', 'y']}},
        {'name': 'cy', 'profile': {'tags': ['x', 'y', 'z']}},
    )
    both = Query().name.length_between(3, 5) & Query().profile.tags.length_between(1, 2)
    assert [d['name'] for d in db.search(both)] == ['bob']
    either = Query().name.length_between(1, 2) | Query().name.length_between(8, 9)
    assert [d['name'] for d in db.search(either)] == ['alexander', 'cy']
    assert [d['name'] for d in db.search(~Query().name.length_between(3, 5))] == ['alexander', 'cy']
    assert [d['name'] for d in db.search(Query().profile.tags.length_between(2, 3))] == ['alexander', 'cy']
