"""Hidden acceptance tests for request 04 (read-only mode)."""
import pytest

from tinydb import Query, TinyDB
from tinydb.storages import JSONStorage, MemoryStorage


def _make_db_file(tmp_path):
    path = tmp_path / 'db.json'
    with TinyDB(path) as db:
        db.insert_multiple([{'name': 'ada', 'n': 1}, {'name': 'grace', 'n': 2}])
        db.table('extra').insert({'k': 'v'})
    return path


def test_read_only_database_can_be_read_but_not_written(tmp_path):
    path = _make_db_file(tmp_path)
    db = TinyDB(path, read_only=True)
    try:
        assert len(db) == 2
        assert [d['name'] for d in db.all()] == ['ada', 'grace']
        assert [d['name'] for d in db] == ['ada', 'grace']
        assert db.search(Query().n == 2)[0]['name'] == 'grace'
        assert db.get(Query().name == 'ada')['n'] == 1
        assert db.count(Query().n > 0) == 2
        assert db.table('extra').all() == [{'k': 'v'}]

        # reads work, but the very same database refuses writes
        with pytest.raises(PermissionError):
            db.insert({'name': 'mallory'})
    finally:
        db.close()


def test_read_only_every_table_write_operation_raises_permission_error(tmp_path):
    path = _make_db_file(tmp_path)
    with TinyDB(path, read_only=True) as db:
        table = db.table('_default')
        q = Query().name == 'ada'

        with pytest.raises(PermissionError):
            table.insert({'name': 'new'})
        with pytest.raises(PermissionError):
            table.insert_multiple([{'name': 'a'}, {'name': 'b'}])
        with pytest.raises(PermissionError):
            table.update({'n': 99}, q)
        with pytest.raises(PermissionError):
            table.upsert({'name': 'ada', 'n': 5}, q)
        with pytest.raises(PermissionError):
            table.remove(q)
        with pytest.raises(PermissionError):
            table.truncate()

        # failed writes left what a reader sees untouched
        assert [d['name'] for d in table.all()] == ['ada', 'grace']


def test_read_only_drop_table_and_drop_tables_raise_permission_error(tmp_path):
    path = _make_db_file(tmp_path)
    with TinyDB(path, read_only=True) as db:
        with pytest.raises(PermissionError):
            db.drop_table('extra')
        with pytest.raises(PermissionError):
            db.drop_tables()


def test_read_only_leaves_database_file_bytes_unchanged(tmp_path):
    path = _make_db_file(tmp_path)
    before = path.read_bytes()

    db = TinyDB(path, read_only=True)
    assert len(db) == 2
    for attempt in (
        lambda: db.insert({'x': 1}),
        lambda: db.update({'n': 0}, Query().n > 0),
        lambda: db.remove(Query().n > 0),
        lambda: db.truncate(),
        lambda: db.drop_tables(),
    ):
        with pytest.raises(PermissionError):
            attempt()
    db.close()

    assert path.read_bytes() == before
    with TinyDB(path) as reopened:
        assert len(reopened) == 2


def test_read_only_false_and_default_behave_as_before(tmp_path):
    path = _make_db_file(tmp_path)

    with TinyDB(path, read_only=False) as db:
        db.insert({'name': 'linus', 'n': 3})
        assert len(db) == 3

    with TinyDB(path) as db:
        assert len(db) == 3
        db.remove(Query().name == 'linus')

    # the same file refuses writes when opened read-only
    with TinyDB(path, read_only=True) as db:
        assert len(db) == 2
        with pytest.raises(PermissionError):
            db.insert({'name': 'again'})


def test_read_only_middleware_can_be_used_directly(tmp_path):
    from tinydb.middlewares import ReadOnlyMiddleware

    path = _make_db_file(tmp_path)
    before = path.read_bytes()

    db = TinyDB(path, storage=ReadOnlyMiddleware(JSONStorage))
    assert [d['name'] for d in db.all()] == ['ada', 'grace']
    with pytest.raises(PermissionError):
        db.insert({'name': 'nope'})
    db.close()

    mw = ReadOnlyMiddleware(JSONStorage)(path)
    assert mw.read()['_default']['1']['name'] == 'ada'
    with pytest.raises(PermissionError):
        mw.write({})
    mw.close()

    assert path.read_bytes() == before


def test_read_only_wraps_a_custom_storage_class():
    db = TinyDB(storage=MemoryStorage, read_only=True)
    assert len(db) == 0
    assert db.all() == []
    with pytest.raises(PermissionError):
        db.insert({'a': 1})
    assert len(db) == 0
