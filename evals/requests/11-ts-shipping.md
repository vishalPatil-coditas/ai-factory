# Add a shipping cost calculator

The shop library prices carts and applies discounts, but it cannot say what
delivery costs. Add an exported function `calculateShipping` that returns the
shipping cost in cents for an order. It must be importable from the package
entry point (`src/index.ts`) like the other helpers, with this signature:

```ts
calculateShipping(subtotalCents: number, options?: { express?: boolean }): number
```

Rules:

- Standard shipping costs 499 cents.
- Orders with a subtotal of 5000 cents or more ship free (0 cents) by standard shipping.
- Express shipping adds 1000 cents to whatever the standard cost would be, so an express order of 5000 cents or more costs 1000 and a smaller one costs 1499.
- An order with a subtotal of 0 has nothing to ship and costs 0, even with express.
- A subtotal that is negative or not a whole number of cents is an error: throw a `ShopError`.

Acceptance points:

- `calculateShipping(2000)` is 499.
- `calculateShipping(5000)` and `calculateShipping(12000)` are 0.
- `calculateShipping(4999, { express: true })` is 1499 and `calculateShipping(5000, { express: true })` is 1000.
- `calculateShipping(0)` and `calculateShipping(0, { express: true })` are 0.
- A negative or fractional subtotal throws `ShopError`.
- Existing behaviour and the existing tests keep working.
