# Three small TinyDB conveniences

TinyDB users keep writing the same few helpers around the library. Add the
three features below. They are independent of each other: each one can be built
and checked on its own.

## Feature 1: filter by length

Add a `length_between(low, high)` method to `Query`, so that
`Query().name.length_between(3, 8)` matches documents where the value of
`name` has a length from 3 to 8. Anything that has a length counts: strings,
lists, tuples and dicts. The bounds are inclusive. A document without the
field, or a value that has no length (such as a number), never matches. If
`low > high`, nothing matches. The result is an ordinary query, so it can be
combined with `&`, `|` and `~` and used with `search`, `count` and the rest of
the table API. Nested fields work too: `Query().profile.tags.length_between(1, 2)`.

## Feature 2: count by field values

Add a `count_where(**fields)` method to `Table`. It returns the number of
documents in which every given field is equal to the given value:
`table.count_where(role='admin', active=True)`. A document that does not have
one of the fields does not match. Called with no arguments it counts all the
documents in the table. Because `TinyDB` forwards unknown attributes to its
default table, `db.count_where(...)` counts in the default table, and
`db.table('users').count_where(...)` counts in a named table.

## Feature 3: first document

Add a `first(cond=None)` method to `TinyDB`. It returns the first document of
the default table, in the order the documents were inserted, or `None` if the
table is empty. If a query is given, it returns the first document that
matches the query, or `None` when nothing matches. The returned value is a
normal `Document`, so its `doc_id` is available.

Acceptance points:

- `Query().f.length_between(low, high)` matches when `low <= len(value) <= high`, with both bounds inclusive.
- `length_between` never matches a missing field or a value without a length, and matches nothing when `low > high`.
- `length_between` combines with `&`, `|` and `~`, and works on nested fields.
- `table.count_where(a=1, b=2)` counts only documents where all the given fields are equal to the given values.
- `count_where()` with no arguments returns the number of documents; a missing field never matches.
- `db.count_where(...)` uses the default table and `db.table(name).count_where(...)` uses that table.
- `db.first()` returns the earliest inserted document of the default table, or `None` for an empty table.
- `db.first(query)` returns the earliest inserted document that matches, or `None` when none does, and the result has a `doc_id`.
