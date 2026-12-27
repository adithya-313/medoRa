# ADR-010: who checks the code on a medicine pack

Status: accepted. Rules: [ADR-010-criteria.md](ADR-010-criteria.md), committed before the providers were compared.
Written by hand: there was nothing to measure, because no provider passed the first hard rule.

## Decision

**own_check**: medoRa compares the code with the invoice, the batch in stock and the catalogue (`cloud/catalogue/pack_codes.py`, and
the same in TypeScript for the counter). No outside service is asked.

## What was found on 27 December 2026

| candidate | H1 documented interface for programs | C1 coverage | C2 time | C3 cost | C4 without internet |
|---|---|---|---|---|---|
| own_check | not needed | every pack whose code can be read and whose batch is in our stock | below the time of a sale | none | works |
| pharmasecure | none found; there is a phone app (psVerify) and an SMS service for people | unknown | unknown | unknown | does not work |
| manufacturers | none found; single makers have their own app or page, such as Zydus Verify | unknown | unknown | unknown | does not work |
| cdsco | none found; its guidance describes the check by a person, step by step | unknown | unknown | unknown | does not work |

"None found" means: not in a search of the web and of the official papers on this day. It does not prove that none exists. A provider
may offer one under contract; that would have to be asked by the owner.

Sources: the psVerify and Zydus Verify pages in Apple's App Store; CDSCO, "Guidance for Identification and Verification of Spurious
Drugs"; CDSCO, "FAQs on QR code", 21 July 2023.

## What our own check can and cannot find

- It finds: another batch number, another month of expiry, another product or maker than on the invoice, and codes that cannot be read.
- It cannot find a **perfect copy**: a false pack with the copied code of a genuine pack of the same batch. Only the maker could
  notice that the same serial number is checked in many places. medoRa therefore never says "genuine", only "matches the invoice".
- A mismatch warns and does not block. The law does not forbid the sale because of an unreadable code, and codes can be damaged.

## When to look again

When a provider or the government publishes an interface. The place for it is `check_scan`: the answer of a provider would be a further
part of the comparison, and a missing answer would never stop a sale.
