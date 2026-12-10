import { ShopError, calculateShipping } from '../../src';

describe('calculateShipping', () => {
  test('standard shipping costs 499 cents below the free threshold', () => {
    expect(calculateShipping(2000)).toBe(499);
    expect(calculateShipping(4999)).toBe(499);
  });

  test('standard shipping is free from 5000 cents', () => {
    expect(calculateShipping(5000)).toBe(0);
    expect(calculateShipping(12000)).toBe(0);
  });

  test('express adds 1000 cents to a paid standard rate', () => {
    expect(calculateShipping(4999, { express: true })).toBe(1499);
    expect(calculateShipping(100, { express: true })).toBe(1499);
  });

  test('express on a free-shipping order costs only the express fee', () => {
    expect(calculateShipping(5000, { express: true })).toBe(1000);
    expect(calculateShipping(20000, { express: true })).toBe(1000);
  });

  test('an empty order costs nothing, express or not', () => {
    expect(calculateShipping(0)).toBe(0);
    expect(calculateShipping(0, { express: true })).toBe(0);
  });

  test('express false behaves like standard shipping', () => {
    expect(calculateShipping(1000, { express: false })).toBe(499);
    expect(calculateShipping(1000, {})).toBe(499);
  });

  test('a negative or fractional subtotal throws a ShopError', () => {
    expect(() => calculateShipping(-1)).toThrow(ShopError);
    expect(() => calculateShipping(10.5)).toThrow(ShopError);
  });
});
