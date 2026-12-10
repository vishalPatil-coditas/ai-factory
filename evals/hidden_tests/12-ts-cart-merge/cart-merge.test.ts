import { Cart, Product } from '../../src';

const mug: Product = { sku: 'MUG', name: 'Mug', priceCents: 800 };
const pen: Product = { sku: 'PEN', name: 'Pen', priceCents: 150 };
const cap: Product = { sku: 'CAP', name: 'Cap', priceCents: 1200 };

describe('Cart.mergeFrom', () => {
  test('adds SKUs the cart does not have yet', () => {
    const a = new Cart();
    a.addItem(mug);
    const b = new Cart();
    b.addItem(pen, 3);
    a.mergeFrom(b);
    expect(a.getQuantity('PEN')).toBe(3);
    expect(a.getQuantity('MUG')).toBe(1);
  });

  test('sums the quantities of SKUs present in both carts', () => {
    const a = new Cart();
    a.addItem(mug, 2);
    const b = new Cart();
    b.addItem(mug, 5);
    a.mergeFrom(b);
    expect(a.getQuantity('MUG')).toBe(7);
    expect(a.items()).toHaveLength(1);
  });

  test('keeps existing lines first and appends new SKUs in the order of the other cart', () => {
    const a = new Cart();
    a.addItem(mug);
    const b = new Cart();
    b.addItem(cap);
    b.addItem(mug);
    b.addItem(pen);
    a.mergeFrom(b);
    expect(a.items().map((line) => line.product.sku)).toEqual(['MUG', 'CAP', 'PEN']);
  });

  test('keeps this cart price when the same SKU has a different price in the other cart', () => {
    const a = new Cart();
    a.addItem(mug, 1);
    const b = new Cart();
    b.addItem({ ...mug, priceCents: 999 }, 2);
    a.mergeFrom(b);
    expect(a.subtotalCents()).toBe(2400);
  });

  test('leaves the other cart unchanged and independent', () => {
    const a = new Cart();
    const b = new Cart();
    b.addItem(pen, 2);
    a.mergeFrom(b);
    b.addItem(pen, 10);
    b.removeItem('PEN');
    expect(a.getQuantity('PEN')).toBe(2);
    const c = new Cart();
    c.addItem(cap, 4);
    new Cart().mergeFrom(c);
    expect(c.items()).toEqual([{ product: cap, quantity: 4 }]);
  });

  test('merging a cart into itself changes nothing', () => {
    const a = new Cart();
    a.addItem(mug, 2);
    a.addItem(pen);
    a.mergeFrom(a);
    expect(a.getQuantity('MUG')).toBe(2);
    expect(a.totalQuantity()).toBe(3);
  });

  test('merging an empty cart changes nothing', () => {
    const a = new Cart();
    a.addItem(mug);
    a.mergeFrom(new Cart());
    expect(a.items()).toEqual([{ product: mug, quantity: 1 }]);
  });

  test('returns the cart itself so merges can be chained', () => {
    const a = new Cart();
    const b = new Cart();
    b.addItem(mug);
    const c = new Cart();
    c.addItem(pen);
    expect(a.mergeFrom(b)).toBe(a);
    expect(a.mergeFrom(b).mergeFrom(c).totalQuantity()).toBe(3);
  });
});
