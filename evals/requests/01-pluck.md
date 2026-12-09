# Add `Table.pluck(field)` to fetch one field from every document

Users often need just one column out of a table, for example every user's
`name`, without writing a list comprehension over `table.all()` each time.
Add a `pluck` method to `Table` that takes a field name and returns a list of
that field's values, one per document, in the order the documents are stored.

Documents that do not have the field are skipped rather than producing `None`
or raising an error. Calling `pluck` on an empty table returns an empty list.
Because `TinyDB` already forwards unknown attributes to its default table,
`db.pluck('name')` should work on the default table as well.

Acceptance points:

- `table.pluck('name')` returns a list with the `name` value of every document that has a `name`, in storage order.
- Documents that lack the field are left out of the result (no `None` placeholders, no exception).
- A field whose value is falsy (`0`, `''`, `False`, `None`) is still a present field, and its value is included.
- `pluck` on an empty table returns `[]`; plucking a field that no document has also returns `[]`.
- Duplicate values are kept: two documents with the same value produce two entries.
- `pluck` works on named tables (`db.table('users').pluck('name')`) and on the default table via `db.pluck('name')`.
- `pluck` does not modify the stored documents.
