# Add `limit` and `skip` to `Table.search`

Paging through large result sets currently means slicing the list that
`Table.search` returns. Extend `Table.search(cond)` so it accepts two optional
keyword-only arguments: `limit` (the maximum number of documents to return,
`None` meaning no limit) and `skip` (how many matching documents to drop from
the start, default `0`). Existing calls like `table.search(cond)` must keep
working unchanged.

Results are in insertion order, and `skip` is applied before `limit`, so
`search(cond, skip=2, limit=3)` returns the third to fifth matching documents.
TinyDB caches query results, so the new arguments must not corrupt that cache:
a limited or skipped search must not cause a later unlimited search for the same
query to return a truncated list, and the list returned to the caller must not
be the cache's own list.

Acceptance points:

- `search(cond, limit=n)` returns at most the first `n` matching documents in insertion order.
- `search(cond, skip=n)` omits the first `n` matching documents.
- `search(cond, skip=a, limit=b)` returns matches `a` through `a + b - 1` (zero-based, in insertion order).
- `limit` and `skip` are keyword-only; passing them positionally raises `TypeError`.
- `skip` beyond the number of matches returns `[]`; `limit=0` returns `[]`.
- A limit larger than the number of matches returns all matches.
- An unlimited `search(cond)` after a limited or skipped `search(cond, ...)` with the same query object still returns all matches, and the reverse order also works.
- Mutating a returned list does not change the results of later searches.
