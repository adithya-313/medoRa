# Compliance: what the law wants at every sale

A sale is checked before it is stored. The answer is **block**, **warn** or **allow**, always with the reason, what can be done now, and the
paragraph of the law. This is not legal advice.

| file | what it does | database? |
| --- | --- | --- |
| `rules.py` | reads a rule and compares it with the facts of a sale | no |
| `facts.py` | collects the facts: class of the medicine, bans, recall, expiry, prescription | yes |
| `approvals.py` | the pharmacist on duty approves exactly this cart | yes |
| `registers.py` | reads the registers, and the audit that looks for gaps | yes |
| `pages.py` | registers and notices for printing | no |
| `preview.py` | what a coming law changes in this shop | yes |

`desktop/src/compliance/rules.ts` decides the same without internet. The routes are in `cloud/api/compliance_routes.py`, the tables in
migration 0015.

## One sale

```
cart: 1 strip Taxim-O 200, no address of the patient

facts      prescription_class = schedule_h1, patient_address = missing, days_to_expiry = 765, ...
rule       prescription.patient_address   applies_to: prescription_class in schedule_x, schedule_h1, schedule_h, antibiotic
                                          broken_if:  patient_address is missing
answer     block: "..." (Drugs Rules 1945, rule 65(3)(1)(d))
           nothing is stored; the audit log notes that a sale was refused, without the patient's name
```

With the address, the bill, the prescription and the lines in the registers (Schedule H1 and antibiotics) are stored together or not at all.

## To change a rule

1. In `data/master/curated/compliance_rules.yaml`, give the old rule an `ends_on` and add the new one with its `starts_on`.
2. Add its two sales to `tests/support/rule_matrix.py`, written from the text of the law and not from the rule.
3. `uv run python -m tools.compliance.write_shared_cases`, then build the snapshot again (`data/README.md`).

No new program version is needed: rules are read from the database at every sale. A new **fact** does need one, in `rules.py`,
`rules.ts` and `facts.py`.

## Decisions

- **Block or warn?** What the law forbids is blocked. Everything else only warns (rule 9 in `PROJECT_RULES.md`).
- Nobody types in which class a medicine has. The database works it out from the ingredients and the day of the sale.
- An approval belongs to one shop and one exact cart, works once, and only for a short time.
- No rules in the database means no sale: an empty table would look like "everything is allowed".
- Entries of a register are never deleted. A return is noted in its line.

## Not there yet

- **No pharmacist has read the printed registers, and no Assistant Drugs Controller has confirmed them.** Needed before the first real shop.
- The rule for all systemic antibiotics (Operation AMRITH) rests on reports; the official circular was not found.
- `price.above_ceiling` compares with the printed ceiling plus GST and only warns: the official list sometimes names a strength
  twice, so a person has to look.
- Screens (Phase 7).
