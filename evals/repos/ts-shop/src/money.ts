import { ShopError } from './errors';

const SYMBOLS: Record<string, string> = { USD: '$', EUR: 'EUR ', GBP: 'GBP ' };

/** Throw unless `value` is a non-negative whole number of cents. */
export function assertCents(value: number): void {
  if (!Number.isInteger(value) || value < 0) {
    throw new ShopError(`invalid amount in cents: ${value}`);
  }
}

/** Format whole cents as a price string, e.g. 1250 -> "$12.50". */
export function formatMoney(cents: number, currency = 'USD'): string {
  if (!Number.isInteger(cents)) {
    throw new ShopError(`invalid amount in cents: ${cents}`);
  }
  const symbol = SYMBOLS[currency];
  if (symbol === undefined) {
    throw new ShopError(`unsupported currency: ${currency}`);
  }
  const sign = cents < 0 ? '-' : '';
  const abs = Math.abs(cents);
  const whole = Math.floor(abs / 100);
  const fraction = String(abs % 100).padStart(2, '0');
  return `${sign}${symbol}${whole}.${fraction}`;
}

/** `percent` percent of `cents`, rounded to the nearest whole cent. */
export function percentOf(cents: number, percent: number): number {
  assertCents(cents);
  if (percent < 0 || percent > 100) {
    throw new ShopError(`invalid percentage: ${percent}`);
  }
  return Math.round((cents * percent) / 100);
}

/** Add up a list of cent amounts. */
export function sumCents(values: number[]): number {
  return values.reduce((total, value) => {
    assertCents(value);
    return total + value;
  }, 0);
}
