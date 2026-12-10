import { Cart, Product, ShopError } from '../src';

const mug: Product = { sku: 'MUG', name: 'Mug', priceCents: 800 };
const pen: Product = { sku: 'PEN', name: 'Pen', priceCents: 150 };

describe('Cart', () => {
  test('adding the same SKU twice increases its quantity', () => {
    const cart = new Cart();
    cart.addItem(mug);
    cart.addItem(mug, 2);
    expect(cart.getQuantity('MUG')).toBe(3);
    expect(cart.items()).toHaveLength(1);
  });

  test('subtotal and total quantity add up over all lines', () => {
    const cart = new Cart();
    cart.addItem(mug, 2);
    cart.addItem(pen, 4);
    expect(cart.subtotalCents()).toBe(2200);
    expect(cart.totalQuantity()).toBe(6);
  });

  test('removeItem reports whether the SKU was in the cart', () => {
    const cart = new Cart();
    cart.addItem(pen);
    expect(cart.removeItem('PEN')).toBe(true);
    expect(cart.removeItem('PEN')).toBe(false);
    expect(cart.isEmpty()).toBe(true);
  });

  test('invalid quantities are rejected', () => {
    const cart = new Cart();
    expect(() => cart.addItem(mug, 0)).toThrow(ShopError);
    expect(() => cart.addItem(mug, 1.5)).toThrow(ShopError);
  });
});
