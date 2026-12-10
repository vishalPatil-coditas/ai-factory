import { Inventory } from '../src';

describe('Inventory', () => {
  test('reserve takes units out of stock only when enough are available', () => {
    const inv = new Inventory();
    inv.setStock('MUG', 5);
    expect(inv.reserve('MUG', 3)).toBe(true);
    expect(inv.stockOf('MUG')).toBe(2);
    expect(inv.reserve('MUG', 3)).toBe(false);
    expect(inv.stockOf('MUG')).toBe(2);
  });

  test('release puts units back and outOfStock lists empty SKUs', () => {
    const inv = new Inventory();
    inv.setStock('PEN', 1);
    inv.reserve('PEN', 1);
    expect(inv.outOfStock()).toEqual(['PEN']);
    inv.release('PEN', 2);
    expect(inv.stockOf('PEN')).toBe(2);
    expect(inv.outOfStock()).toEqual([]);
  });
});
