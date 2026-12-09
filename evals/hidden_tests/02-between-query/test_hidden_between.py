"""Hidden acceptance tests for request 02 (Query.between)."""
from tinydb import Query, TinyDB, where
from tinydb.storages import MemoryStorage


def _db_with(*docs):
    db = TinyDB(storage=MemoryStorage)
    db.insert_multiple(docs)
    return db


def test_between_matches_values_in_range():
    db = _db_with({'age': 10}, {'age': 20}, {'age': 25}, {'age': 40})
    result = db.search(Query().age.between(15, 30))
    assert [d['age'] for d in result] == [20, 25]


def test_between_is_inclusive_on_both_bounds():
    db = _db_with({'age': 17}, {'age': 18}, {'age': 30}, {'age': 31})
    result = db.search(Query().age.between(18, 30))
    assert [d['age'] for d in result] == [18, 30]
    assert db.search(Query().age.between(18, 18)) == [{'age': 18}]


def test_between_does_not_match_documents_missing_the_field():
    db = _db_with({'age': 20}, {'name': 'no age'}, {})
    assert db.search(Query().age.between(0, 100)) == [{'age': 20}]
    assert db.count(Query().age.between(0, 100)) == 1


def test_between_with_low_greater_than_high_matches_nothing():
    db = _db_with({'age': 5}, {'age': 10}, {'age': 15})
    assert db.search(Query().age.between(15, 5)) == []
    assert db.count(Query().age.between(10, 9)) == 0


def test_between_combines_with_and_or_and_not():
    db = _db_with(
        {'age': 12, 'team': 'a'},
        {'age': 22, 'team': 'a'},
        {'age': 24, 'team': 'b'},
        {'age': 70, 'team': 'b'},
    )
    q = Query()

    both = db.search(q.age.between(20, 30) & (q.team == 'a'))
    assert [d['age'] for d in both] == [22]

    either = db.search(q.age.between(0, 15) | q.age.between(60, 80))
    assert [d['age'] for d in either] == [12, 70]

    outside = db.search(~q.age.between(20, 30))
    assert [d['age'] for d in outside] == [12, 70]


def test_between_supports_nested_fields_and_where():
    db = _db_with(
        {'stats': {'score': 0}},
        {'stats': {'score': 3}},
        {'stats': {'score': 5}},
        {'stats': {'score': 9}},
        {'stats': {}},
        {'stats': 'not a dict'},
    )
    nested = db.search(Query().stats.score.between(1, 5))
    assert [d['stats']['score'] for d in nested] == [3, 5]

    via_where = db.search(where('stats').score.between(1, 5))
    assert via_where == nested


def test_between_works_with_contains_and_floats_and_strings():
    db = _db_with({'x': 1.5}, {'x': 2.5}, {'name': 'bob'}, {'name': 'carol'}, {'name': 'zed'})
    assert db.contains(Query().x.between(2, 3))
    assert not db.contains(Query().x.between(10, 20))
    names = db.search(Query().name.between('b', 'd'))
    assert [d['name'] for d in names] == ['bob', 'carol']
