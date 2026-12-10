/** A product that can be put in a cart. Prices are whole cents. */
export interface Product {
  sku: string;
  name: string;
  priceCents: number;
}

/** A product together with how many of it are in a cart. */
export interface CartItem {
  product: Product;
  quantity: number;
}

/** A discount: either a percentage off or a fixed amount off, in cents. */
export type Discount =
  | { kind: 'percent'; percent: number }
  | { kind: 'fixed'; amountCents: number };
