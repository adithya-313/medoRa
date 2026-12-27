# ADR-010 criteria: who checks the code on a medicine pack

These rules were committed before the providers were compared. They may not change afterwards.

## Question

Since August 2023 the packs of 300 brands carry a QR code or barcode (Schedule H2); more groups follow in July 2027 and 2028. Reading
the code is easy. Whether it is genuine, only somebody can say who knows all genuine codes. Whom does medoRa ask?

## Candidates

1. **own_check**: nobody outside. medoRa compares the code with the invoice, the batch in stock and the catalogue.
2. **pharmasecure**: the service of PharmaSecure.
3. **manufacturers**: the check pages of the single manufacturers.
4. **cdsco**: a service of the central drug authority.

## Hard rules (failing one disqualifies)

- **H1 documented:** there is a published interface for programs, or a contract with one. A web page for people does not count.
- **H2 allowed:** its terms allow a pharmacy program to ask automatically.
- **H3 private:** the question contains nothing about the patient or the bill.

## Compared

- C1 coverage: share of the 500 best-selling medicines in Kerala that it knows.
- C2 time: p95 of an answer, from the owner's laptop.
- C3 cost for 1,000 questions.
- C4 what happens without internet.

A value that nobody publishes is written down as "unknown", never estimated.

## Decision rule

`own_check` is always done, because it works without internet and costs nothing. A provider is added only if it passes H1 to H3 and
C1 is known and at least 30%. If several do, take the highest C1. No answer from a provider ever blocks a sale by itself.
