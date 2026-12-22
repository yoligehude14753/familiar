# Work contract

## Scope

The one job is to compare Taobao listing snapshots supplied and authorized by the user, match requested SKUs exactly, calculate a provisional total, and prepare a local order-review summary. This package does not use Taobao APIs, browser automation, or the referenced AI-Shopping-auto bridge.

## Input contract

The runtime input is UTF-8 JSON using `taobao-shopping-snapshot/v1`:

- `user_authorized_private_processing` must be `true`.
- `request` contains `currency` (uppercase ISO currency), optional `budget_minor`, `destination_ref`, `max_quote_age_minutes`, and non-empty `items` containing unique `product_id`, `sku_id`, and positive integer `quantity` values.
- `listings` is a non-empty array of unique `listing_id` objects. Each listing contains `seller`, `source_ref`, `currency`, timezone-qualified `observed_at`, `destination_ref`, `items`, and `fees`.
- Listing items contain `product_id`, `sku_id`, `title`, integer `unit_price_minor`, and boolean `available`. Each requested product/SKU pair must be present and available.
- `fees` contains non-negative `shipping_minor` and `other_minor`. Optional `coupon` contains a description, non-negative `discount_minor`, and explicit boolean `eligible`. A coupon without confirmed eligibility contributes no discount.

The destination reference must be opaque and user controlled. Never put a street address, recipient name, phone, login, cookie, order number, payment detail, or credential in the package or evidence. `source_ref` should be a user-provided listing URL or a local evidence identifier, not a credential-bearing URL.

## Output contract

The script emits `taobao-order-draft/v1` with the input SHA-256, run ID, exact matched SKU lines, integer arithmetic, eligible candidates sorted by total then listing ID, explicit exclusions and warnings, and `status` set to `awaiting_user_confirmation` or `no_eligible_candidate`. It reports `checkout_state: not_opened`, `payment_status: not_started`, and `external_write_performed: false`.

## Acceptance

- No SKU substitution; product and SKU identifiers match the request exactly.
- Quantity and money arithmetic use integers and the requested currency.
- Missing, unavailable, stale, future-dated, destination-mismatched, over-budget, or invalid quotes cannot be recommended.
- Unconfirmed coupons are not deducted.
- Input is never overwritten by output.
- No cart, order, account, or payment operation is performed.
- `familiar_verified` remains false until an independently recorded Familiar integration run exists.

## Commands

```text
python3 -I scripts/taobao_order.py prepare --input INPUT.json --out OUTPUT.json --run-id ID --as-of ISO_TIMESTAMP
python3 -I scripts/taobao_order.py audit-materials --manifest assets/manifest.json --out OUTPUT.json --run-id ID
```

`prepare` requires a real, authorized user input. `audit-materials` checks manifest metadata and file existence without reading source contents. A blocked audit is not a product run.
