import { ShopError } from './errors';
import { assertCents, sumCents } from './money';
import { CartItem, Product } from './types';

function assertQuantity(quantity: number): void {
  if (!Number.isInteger(quantity) || quantity <= 0) {
    throw new ShopError(`quantity must be a positive whole number, got ${quantity}`);
  }
}

/** A shopping cart: products keyed by SKU, in the order they were first added. */
export class Cart {
  private readonly lines = new Map<string, CartItem>();

  /** Add `quantity` of a product; adding the same SKU again increases its quantity. */
  addItem(product: Product, quantity = 1): void {
    assertQuantity(quantity);
    assertCents(product.priceCents);
    const existing = this.lines.get(product.sku);
    if (existing) {
      existing.quantity += quantity;
    } else {
      this.lines.set(product.sku, { product: { ...product }, quantity });
    }
  }

  /** Remove a SKU from the cart. Returns true if it was there. */
  removeItem(sku: string): boolean {
    return this.lines.delete(sku);
  }

  /** How many of `sku` are in the cart (0 if none). */
  getQuantity(sku: string): number {
    return this.lines.get(sku)?.quantity ?? 0;
  }

  /** Copies of the cart lines, in insertion order. */
  items(): CartItem[] {
    return [...this.lines.values()].map((line) => ({
      product: { ...line.product },
      quantity: line.quantity,
    }));
  }

  /** Total number of units across all lines. */
  totalQuantity(): number {
    return [...this.lines.values()].reduce((sum, line) => sum + line.quantity, 0);
  }

  /** Sum of price times quantity over all lines, in cents. */
  subtotalCents(): number {
    return sumCents([...this.lines.values()].map((line) => line.product.priceCents * line.quantity));
  }

  isEmpty(): boolean {
    return this.lines.size === 0;
  }

  clear(): void {
    this.lines.clear();
  }
}
