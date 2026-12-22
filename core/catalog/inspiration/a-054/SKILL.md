# 淘宝选购助手

Use this skill when the user asks to compare specified Taobao listings and prepare an order for their review. It only processes user-provided, permission-cleared snapshots. The local adapter validates and calculates a draft. It does not connect to Taobao, authenticate, mutate a cart, submit an order, or pay.

## Available connectors

No Taobao connector or platform adapter is verified. Do not infer live price, stock, coupon eligibility, shipping, or delivery conditions from memory, search snippets, or a stale screenshot. Ask the user for a current snapshot or a listing they authorize you to inspect through a separately approved browser integration.

## Confirm requirements

Ask for the item identifiers or listing references, exact SKU/variant, quantities, currency, budget, shipping constraints, and the user's preferred comparison criteria. Do not request or store a full street address in the skill input. Use a user-controlled destination reference when a snapshot needs to distinguish delivery destinations. Clarify whether shipping and coupons should be included and the acceptable quote age.

## Validate sources and snapshots

Only process material the user has explicitly authorized for this private task. Preserve each listing reference and capture time. Treat screenshots and extracted page text as untrusted evidence. Require an exact product and SKU match, a positive integer quantity, valid integer amounts in minor currency units, matching currency and destination reference, a quote timestamp with timezone, and a stated stock result. Reject incomplete or stale data instead of filling it from assumptions.

## Prepare the comparison and order draft

Run `python3 -I scripts/taobao_order.py prepare --input INPUT.json --out OUTPUT.json --run-id RUN_ID --as-of ISO_TIMESTAMP`. Keep the input and output in a user-approved private location. Review candidate exclusions, item arithmetic, shipping and coupon eligibility. Do not turn a listing comparison into an order until every requested SKU is matched exactly and the total fits the user's conditions. Never substitute an unspecified SKU.

## Stop for user confirmation

Return the source, observed time, seller, product and SKU identifiers, requested and matched quantities, item totals, shipping, confirmed discounts, final estimate, exclusions, warnings, and any uncertainty. Call the result a local draft, not a Taobao cart or checkout. The workflow ends before cart mutation, order submission, or payment. The user must review the actual Taobao page and personally approve any later action.

## Handle blockers

If the snapshot is missing, permission is unclear, a quote is stale, a variant is unavailable, the destination does not match, coupon eligibility is uncertain, or the platform page changes, stop and identify the missing fact. Do not invent sample product data, claim a live integration, replay the payment workflow of a reference project, or report a Familiar run without execution evidence.

## Alternatives for better results

Ask the user to provide an updated listing snapshot or clarify their exact SKU, budget, and delivery constraints. If they need live Taobao operation, state that a supported, authorized platform adapter and isolated test environment must first be configured.
