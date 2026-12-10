# Merge one cart into another

When a shopper signs in, the cart they built as a guest has to be combined
with the cart saved on their account. Add a `mergeFrom(other: Cart)` method to
the existing `Cart` class that adds everything in `other` to this cart and
returns this cart, so calls can be chained.

Rules:

- A SKU that is not in this cart yet is added with the quantity it has in `other`. New SKUs are appended after the existing lines, in the order they appear in `other`.
- A SKU that is already in this cart has its quantity increased by the quantity in `other`. The product details (name and price) already in this cart are kept.
- `other` is not changed, and later changes to `other` do not affect this cart.
- Merging a cart into itself changes nothing.
- Merging an empty cart changes nothing.

Acceptance points:

- After `a.mergeFrom(b)`, `a.getQuantity(sku)` is the sum of both carts' quantities for every SKU.
- `a.items()` lists the existing lines first, then the new SKUs in the order of `b`.
- When both carts hold the same SKU at different prices, this cart's price is kept.
- `b` has the same lines and quantities after the merge as before it.
- `a.mergeFrom(a)` leaves `a` unchanged.
- `a.mergeFrom(b)` returns `a`.
- Existing behaviour and the existing tests keep working.
