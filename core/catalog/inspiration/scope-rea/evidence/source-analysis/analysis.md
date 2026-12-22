# Static source analysis

Question: Trace checkout to cart total and tax formatting

This report describes source text only. It does not establish runtime behavior.

## Reachable files
- `checkout.mjs` sha256 `1628ec7cfa4d4530cd8bc0fadf8fc075303bfe193e94158f5f564296916008f8`
  - line 1: imports `./shared.mjs` -> `shared.mjs`
- `entry.mjs` sha256 `c620a046f32bf85c0c8df9ec97b764bf4b1c6ca9e7d4a4c231a71bc0141202d0`
  - line 1: imports `./shared.mjs` -> `shared.mjs`
  - line 3: imports `./checkout.mjs` -> `checkout.mjs`
- `shared.mjs` sha256 `3f57ad7060ec8ad2143bd28671f1347e44ee0a6ab5f3eeeb2d87294b313e33fa`

## Evidence

- `checkout.mjs:1` `import { Cart, formatPrice, TAX_RATE } from "./shared.mjs";`
- `checkout.mjs:2` `export function checkout(prices) {`
- `checkout.mjs:3` `const cart = new Cart();`
- `checkout.mjs:4` `prices.forEach((price) => cart.add(price));`
- `checkout.mjs:5` `return formatPrice(cart.total() * (1 + TAX_RATE));`
- `entry.mjs:1` `import { formatPrice } from "./shared.mjs";`
- `entry.mjs:2` `console.log(formatPrice(1));`
- `entry.mjs:3` `import("./checkout.mjs").then(({ checkout }) => console.log(checkout([1, 2])));`
- `shared.mjs:1` `export class Cart {`
- `shared.mjs:2` `constructor() {`
- `shared.mjs:5` `add(price) {`
- `shared.mjs:6` `this.items.push(price);`
- `shared.mjs:9` `total() {`
- `shared.mjs:10` `return this.items.reduce((sum, price) => sum + price, 0);`
- `shared.mjs:13` `export const formatPrice = (value) => `$${value.toFixed(2)}`;`
- `shared.mjs:14` `export const TAX_RATE = 0.08;`

## Limits

- Source is not a compiled target
- No runtime observation
- No binary behavior claimed
