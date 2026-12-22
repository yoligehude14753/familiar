# Acceptance checks

- Verify the selected listing has the exact requested product and SKU identifiers.
- Verify quantity, currency, item subtotal, shipping, other fees, and confirmed coupon arithmetic against the supplied snapshot.
- Verify each quote is recent enough, future-dated quotes are excluded, and destination references match.
- Verify unavailable or incomplete candidates are not recommended and every exclusion is visible.
- Verify the output explicitly states that checkout was not opened, payment was not started, and no external write occurred.
- Compare the output with the actual listing page only when a supported, authorized platform adapter and test account are available.

The first five checks can be exercised against approved input data. The last check is blocked in this package. No authorized Taobao input, platform integration, isolated account, or authentic run recording is currently available. Tests that verify validation boundaries are not shopping-result evidence.
