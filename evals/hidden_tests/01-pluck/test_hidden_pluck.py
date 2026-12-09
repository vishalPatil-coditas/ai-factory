"""Hidden acceptance tests for request 01 (Table.pluck)."""
from tinydb import TinyDB
from tinydb.storages import MemoryStorage


def _memory_db():
    return TinyDB(storage=MemoryStorage)


def test_pluck_returns_values_in_storage_order():
    db = _memory_db()
    db.insert_multiple([
        {'name': 'ada', 'age': 36},
        {'name': 'grace', 'age': 45},
        {'name': 'linus', 'age': 28},
    ])
    assert db.table('_default').pluck('name') == ['ada', 'grace', 'linus']
    assert db.table('_default').pluck('age') == [36, 45, 28]


def test_pluck_skips_documents_without_the_field():
    db = _memory_db()
    table = db.table('people')
    table.insert_multiple([
        {'name': 'ada'},
        {'age': 45},
        {'name': 'linus', 'age': 28},
        {},
    ])
    assert table.pluck('name') == ['ada', 'linus']
    assert table.pluck('age') == [45, 28]


def test_pluck_keeps_falsy_values():
    table = _memory_db().table('flags')
    table.insert_multiple([
        {'v': 0},
        {'v': ''},
        {'v': False},
        {'v': None},
        {'other': 1},
        {'v': 7},
    ])
    assert table.pluck('v') == [0, '', False, None, 7]


def test_pluck_on_empty_table_and_unknown_field_returns_empty_list():
    table = _memory_db().table('empty')
    assert table.pluck('name') == []

    table.insert_multiple([{'a': 1}, {'b': 2}])
    assert table.pluck('missing') == []


def test_pluck_keeps_duplicates_and_does_not_modify_documents():
    table = _memory_db().table('dupes')
    table.insert_multiple([{'c': 'red', 'n': 1}, {'c': 'red', 'n': 2}, {'c': 'blue'}])
    before = [dict(d) for d in table.all()]

    assert table.pluck('c') == ['red', 'red', 'blue']

    assert [dict(d) for d in table.all()] == before
    assert len(table) == 3


def test_pluck_on_default_table_via_database_and_named_tables_are_separate():
    db = _memory_db()
    db.insert_multiple([{'name': 'default-1'}, {'name': 'default-2'}])
    db.table('users').insert({'name': 'user-1'})

    assert db.pluck('name') == ['default-1', 'default-2']
    assert db.table('users').pluck('name') == ['user-1']


def test_pluck_reads_from_a_json_file_database(tmp_path):
    path = tmp_path / 'db.json'
    with TinyDB(path) as db:
        db.insert_multiple([{'k': i} for i in range(12)] + [{'other': 1}])

    with TinyDB(path) as db:
        assert db.table('_default').pluck('k') == list(range(12))
