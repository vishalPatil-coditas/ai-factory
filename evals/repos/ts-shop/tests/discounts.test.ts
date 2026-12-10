import { ShopError, applyDiscount, lookupDiscount } from '../src';

describe('discounts', () => {
  test('percent and fixed codes reduce the subtotal', () => {
    expect(applyDiscount(2000, 'SAVE10')).toBe(1800);
    expect(applyDiscount(2000, 'FIVEOFF')).toBe(1500);
  });

  test('codes are case-insensitive and unknown codes throw', () => {
    expect(lookupDiscount(' save25 ')).toEqual({ kind: 'percent', percent: 25 });
    expect(() => applyDiscount(1000, 'NOPE')).toThrow(ShopError);
    expect(applyDiscount(300, 'FIVEOFF')).toBe(0);
  });
});
