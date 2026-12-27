# Billing

From the cart to the stored bill. Money is whole paise everywhere.

| file | what it does | database? |
| --- | --- | --- |
| `pricing.py` | discounts, GST, rounding, returns: arithmetic only | no |
| `fefo.py` | which batch is sold: the first to expire, never an expired one | no |
| `documents.py` | tax numbers, bill numbers, e-invoice file | no |
| `storage.py` | stores a sale: lock, choose, price, write | yes |
| `returns.py` | stores a credit note | yes |
| `customers.py` | customers and their credit account (udhaar) | yes |
| `reading.py` | reads a bill again | yes |

`desktop/src/billing/pricing.ts` and `fefo.ts` have the same rules for a counter without internet. The routes are in
`cloud/api/billing_routes.py`, the tables in migration 0013.

## One example

10 tablets (one strip) at MRP ₹105.00, 5% GST, 10% discount:

```
gross            105.00      10 of 10 tablets
discount          10.50      10%
total             94.50      the customer's price, GST inside
CGST, SGST         2.25 each 94.50 x 5/210
taxable           90.00
to pay            95.00      rounded to the rupee, round off +0.50
```

## To change a rule

1. Change `pricing.py` **and** `pricing.ts`.
2. Change `work_out` in `tools/billing/write_golden_bills.py`. It calculates the same in a different way, on purpose.
3. Run `uv run python -m tools.billing.write_golden_bills` and `uv run python -m tools.billing.write_random_carts`, and look at the
   difference in git: only the bills you expected may change.
4. Give `docs/billing/bills-to-check.md` to the pharmacist or accountant again.

## Decisions

- Loose units are rounded down, so the price never exceeds the share of the MRP.
- CGST and SGST are rounded separately per line and are always equal.
- A discount on the whole bill is spread over the lines before tax.
- Controlled drugs still need a pharmacist on duty (Phase 3), and the credit limit is checked by the database.
- The server decides the time of a bill, so nobody can sell in the past.

## Compared with the law

Read on 27 December 2026 on the pages of the tax department (taxinformation.cbic.gov.in). This is not legal advice and does not
replace the check by an accountant.

| our rule | the text |
| --- | --- |
| tax inside a price: price x rate / (100 + all rates) | Rule 35 of the CGST Rules |
| a sum in rupees: 50 paise or more go up | Section 170 of the CGST Act |
| a discount printed on the bill lowers the taxable amount | Section 15(3)(a) of the CGST Act |

**One question is open:** rounding up can make a customer pay a few paise more than the printed prices together, such as ₹31.00 for a
strip with the MRP ₹30.91. Shops do this every day, but the law forbids selling above the MRP. `rounds_to_rupee=False` in a cart
switches the rounding off. Ask the accountant.

## Not there yet

- **30 bills have not been checked by a pharmacist or accountant.** This must happen before the first real shop uses billing
  (rule 8 in `PROJECT_RULES.md`).
- E-invoices are built but not sent: that needs the shop's login at the government's portal. The file was compared with published
  descriptions of form INV-01, not with the portal itself.
- No sale without internet (Phase 8) and no screen (Phase 7).
- The tax rate comes from the product. Changing many products when a rate changes comes with the catalogue screens.
