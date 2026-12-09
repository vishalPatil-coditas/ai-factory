# Add a `between` test to `Query`

Users frequently filter on a numeric (or otherwise ordered) range, today
written as `(Query().age >= 18) & (Query().age <= 30)`. Add a
`between(low, high)` method to `Query` so the same filter reads
`Query().age.between(18, 30)`.

The range is inclusive at both ends. The result is an ordinary query, so it can
be combined with other queries using `&` and `|` (and negated with `~`) and
passed to `search`, `count`, `get`, `update`, `remove` and the rest of the
table API. A document that does not have the field never matches. Like the
existing comparison operators (`>`, `<=`, ...), it works with any values that
Python can order, such as numbers or strings.

Acceptance points:

- `Query().field.between(low, high)` matches documents whose `field` value `v` satisfies `low <= v <= high`.
- Both bounds are inclusive: a value equal to `low` or equal to `high` matches.
- Documents missing the field do not match.
- If `low > high`, nothing matches.
- It combines with other queries: `between(...) & (Query().other == x)` and `between(...) | between(...)` give the expected results.
- Nested fields work: `Query().stats.score.between(1, 5)`.
- Works with numbers (ints and floats) and strings, and with `table.search`, `table.count` and `table.contains`.
- Negation works: `~Query().field.between(low, high)`.
