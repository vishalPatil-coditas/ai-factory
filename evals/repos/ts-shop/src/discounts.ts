import { ShopError } from './errors';
import { assertCents, percentOf } from './money';
import { Discount } from './types';

const CODES: Record<string, Discount> = {
  SAVE10: { kind: 'percent', percent: 10 },
  SAVE25: { kind: 'percent', percent: 25 },
  FIVEOFF: { kind: 'fixed', amountCents: 500 },
};

/** Look up a discount by code (case-insensitive). Throws on an unknown code. */
export function lookupDiscount(code: string): Discount {
  const discount = CODES[code.trim().toUpperCase()];
  if (discount === undefined) {
    throw new ShopError(`unknown discount code: ${code}`);
  }
  return discount;
}

/** The amount in cents a discount takes off `subtotalCents`; never more than the subtotal. */
export function discountAmount(subtotalCents: number, discount: Discount): number {
  assertCents(subtotalCents);
  const raw = discount.kind === 'percent' ? percentOf(subtotalCents, discount.percent) : discount.amountCents;
  return Math.min(raw, subtotalCents);
}

/** The subtotal after applying the discount code, in cents. */
export function applyDiscount(subtotalCents: number, code: string): number {
  return subtotalCents - discountAmount(subtotalCents, lookupDiscount(code));
}
