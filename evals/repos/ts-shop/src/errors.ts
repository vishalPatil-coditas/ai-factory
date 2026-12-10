/** Error raised for every invalid operation in the shop library. */
export class ShopError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ShopError';
  }
}
