# Buying: orders, deliveries, claims, counting, reports, files

Where to begin reading: `cloud/purchasing/orders.py`, then `invoices.py`. The tables are in migration `0018_purchasing.py`.

## The steps

```
order    draft --> sent --> part_received --> received --> closed        closing early needs a reason
claim    draft --> sent --> part_credited --> credited                   closing early needs a reason
count    open --> submitted --> approved or rejected                     never by the person who counted
file     open --> done or cancelled                                      unclear lines wait for a person
```

The database checks the same steps a second time. A program with a mistake cannot jump over one.

## Decisions

- **Only goods move an order on.** Nobody can say by hand that an order has arrived. Free strips do not fill it: "10 + 1" is a delivery of 10.
- **Prices of suppliers are without GST**, as on Indian trade invoices. Up to one rupee of difference between lines and total is rounding; more is refused.
- **The real cost** of a strip includes the free ones: 10 + 1 for ₹800 cost ₹72.73 each. Margins and stock values use this.
- **A known batch with another expiry or MRP is refused.** One of the two is a typing mistake, and a wrong expiry is dangerous.
- **The number in the books is not shown to the person who counts.**
- **Only the same medicine is booked without a question**: same brand words, same strengths, same additions such as "Forte". Everything else goes to a
  person once, and the answer is remembered per supplier.
- **A new medicine needs its schedule.** Without it, a prescription medicine could be sold as an ordinary one.

## How well files are matched

Written down on 28 December 2026, **before** the first measurement:

| | target |
| --- | --- |
| lines that get the wrong medicine without a question | at most 0.5% |
| lines of a first file that need no person | at least 50% |
| lines of the next file of the same supplier that need no person | 100% of the names seen before |

The names are the 1,000 hand-written entries of ADR-007 among 2,000 others. A real Marg export does not exist yet; the measurement has to be repeated
with one. The numbers are on the showcase page of phase 9.

## Not possible yet

- **Sending orders into Marg ERP or Pharmarack.** Neither has a public description of its interface. Orders are printed or saved as a CSV file.
- **Checking the signature of an e-invoice.** The key of the government's portal is only given to registered users. The arithmetic, the tax numbers and the
  buyer are checked.
- **50 real invoices.** The tests use 50 invented ones in the official form INV-01.
- **An accountant** has to look at the GSTR-1 and GSTR-3B figures before the first real shop uses them. One table is missing on purpose: large bills
  to private customers in other states (B2CL) are counted with all others, because the counter cannot write such bills yet.
