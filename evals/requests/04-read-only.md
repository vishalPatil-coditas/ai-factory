# Add a read-only mode to TinyDB

Some programs only need to inspect a database file and must never change it,
for example a reporting script pointed at production data. Add a read-only
mode: `TinyDB(path, read_only=True)` opens the database so that reads work as
usual and every write is refused.

Implement this with a new `ReadOnlyMiddleware` in `tinydb/middlewares.py`
that wraps a storage class, like the existing middlewares do. `TinyDB` uses it
when `read_only=True` is passed, wrapping whichever storage is in use (the
default `JSONStorage` or a custom one given with `storage=`). Any attempt to
write through the database raises `PermissionError`, and the underlying file is
left byte-for-byte unchanged.

Acceptance points:

- `TinyDB(path, read_only=True)` can read an existing database file: `all()`, `search()`, `get()`, `len()`, iteration and `count()` return the stored data.
- `insert`, `insert_multiple`, `update`, `upsert`, `remove` and `truncate` on a table of a read-only database raise `PermissionError`.
- `drop_table` (of an existing table) and `drop_tables` also raise `PermissionError`.
- The database file's bytes are identical before and after failed write attempts and after closing the database.
- `read_only=False`, or omitting the argument, behaves exactly as before.
- `ReadOnlyMiddleware` can be used directly: `TinyDB(path, storage=ReadOnlyMiddleware(JSONStorage))` behaves the same as `read_only=True`, and its `write` raises `PermissionError`.
- `read_only=True` also works with a custom storage class: `TinyDB(storage=MemoryStorage, read_only=True)` reads normally and refuses writes.
