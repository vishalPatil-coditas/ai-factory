"""Hidden acceptance tests for request 05, feature 2 (Table.count_where)."""
from tinydb import TinyDB
from tinydb.storages import MemoryStorage

USERS = [
    {'name': 'ann', 'role': 'admin', 'active': True},
    {'name': 'bob', 'role': 'admin', 'active': False},
    {'name': 'cy', 'role': 'user', 'active': True},
    {'name': 'di', 'role': 'user'},
]


def _users_table():
    db = TinyDB(storage=MemoryStorage)
    table = db.table('users')
    table.insert_multiple(USERS)
    return db, table


def test_count_where_counts_documents_matching_one_field():
    _, table = _users_table()
    assert table.count_where(role='admin') == 2
    assert table.count_where(role='user') == 2
    assert table.count_where(role='guest') == 0


def test_count_where_requires_all_fields_to_match():
    _, table = _users_table()
    assert table.count_where(role='admin', active=True) == 1
    assert table.count_where(role='user', active=False) == 0
    assert table.count_where(role='admin', active=True, name='bob') == 0


def test_count_where_without_arguments_counts_everything():
    _, table = _users_table()
    assert table.count_where() == 4
    empty = TinyDB(storage=MemoryStorage).table('empty')
    assert empty.count_where() == 0


def test_count_where_never_matches_a_missing_field():
    _, table = _users_table()
    assert table.count_where(active=True) == 2
    assert table.count_where(nickname='x') == 0


def test_count_where_on_the_database_uses_the_default_table():
    db, table = _users_table()
    db.insert_multiple([{'role': 'admin'}, {'role': 'admin'}, {'role': 'user'}])
    assert db.count_where(role='admin') == 2
    assert table.count_where(role='admin') == 2


def test_count_where_does_not_change_the_table():
    _, table = _users_table()
    table.count_where(role='admin')
    assert table.all() == USERS
    assert len(table) == 4
