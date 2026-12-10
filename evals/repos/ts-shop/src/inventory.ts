import { ShopError } from './errors';

/** Stock levels per SKU, with reservation of units. */
export class Inventory {
  private readonly stock = new Map<string, number>();

  /** Set the number of units in stock for a SKU. */
  setStock(sku: string, quantity: number): void {
    if (!Number.isInteger(quantity) || quantity < 0) {
      throw new ShopError(`invalid stock level: ${quantity}`);
    }
    this.stock.set(sku, quantity);
  }

  /** Units in stock for a SKU (0 for unknown SKUs). */
  stockOf(sku: string): number {
    return this.stock.get(sku) ?? 0;
  }

  /** Take `quantity` units out of stock. Returns false (and changes nothing) if there are not enough. */
  reserve(sku: string, quantity: number): boolean {
    if (!Number.isInteger(quantity) || quantity <= 0) {
      throw new ShopError(`invalid quantity: ${quantity}`);
    }
    const available = this.stockOf(sku);
    if (available < quantity) {
      return false;
    }
    this.stock.set(sku, available - quantity);
    return true;
  }

  /** Put `quantity` units back into stock. */
  release(sku: string, quantity: number): void {
    if (!Number.isInteger(quantity) || quantity <= 0) {
      throw new ShopError(`invalid quantity: ${quantity}`);
    }
    this.stock.set(sku, this.stockOf(sku) + quantity);
  }

  /** SKUs that currently have no units in stock, sorted. */
  outOfStock(): string[] {
    return [...this.stock.entries()]
      .filter(([, quantity]) => quantity === 0)
      .map(([sku]) => sku)
      .sort();
  }
}
