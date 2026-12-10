import { formatMoney, percentOf } from '../src';

describe('money', () => {
  test('formatMoney formats whole cents with two decimals', () => {
    expect(formatMoney(1250)).toBe('$12.50');
    expect(formatMoney(5)).toBe('$0.05');
    expect(formatMoney(-199)).toBe('-$1.99');
  });

  test('percentOf rounds to the nearest cent', () => {
    expect(percentOf(999, 10)).toBe(100);
    expect(percentOf(1000, 25)).toBe(250);
  });
});
