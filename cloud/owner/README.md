# Owner: what the owner app shows

Reads bills, ledger, registers and invoices, and turns them into a few numbers. Nearly nothing is stored here, so nothing can differ from the real data.

| file | what it does | database? |
| --- | --- | --- |
| `numbers.yaml`, `numbers.py` | every limit, with where it comes from | no |
| `day.py` | today, hour by hour, beside the same day last week | yes |
| `risk.py` | what expires in 8 weeks, and what to do about it | yes |
| `readiness.py` | the light for an inspection; are the counters connected and backed up | yes |
| `health.py` | the Shop Health Score: from facts to points | no |
| `facts.py` | the facts of the score, for any day in the past | yes |
| `value.py` | "What medoRa did for you", every rupee with its proof | yes |
| `avoided.py` | which sales an order in time has made possible | no |
| `value_check.py` | calculates the report again from ledger and audit log | yes |
| `refills.py`, `customers.py` | who may come for a refill: an estimate | no, yes |
| `goals.py`, `plans.py` | goals of a month, forgiving weekly targets, settings | no, yes |
| `unusual.py`, `team.py` | unusual days, notes, one's own work, wins, birthdays | no, yes |
| `inbox.py` | what waits for a yes or no; requests to the counter | yes |
| `messages.py` | the texts for WhatsApp | no |

The routes are in `cloud/api/owner_routes.py`, the tables in migration 0020, the screens in `owner/app`.

## One rupee on its way

```
the owner taps "Sell this first"          pharmacist_tasks: sell_first, batch B7, 60 tablets
the counter sells 20 of them              bills, stock_movements
end of the month                          value.py: 20 tablets x what one has cost (invoice) = ₹133.34, proof: bill K1/2627/000123
before anybody sees it                    value_check.py: the ledger has -20 of B7 on this bill, after the request; the invoice gives the same cost
```

If the check finds one difference, the app shows no amount, only "we are checking".

## Rules

1. **Claim too little rather than too much.** Refills are not in the total, because medoRa does not remind patients yet.
2. **An alert about a person is a question.** The person sees the same alert and can answer. Missing stock names nobody.
3. **Nothing private on the first screen.** The phone keeps its last answer for times without internet, so it contains no name of a patient or customer.
4. **A birthday is shared only by the person.** The database refuses it for anybody else. Deleting it leaves nothing.

## To change something

- A limit: `numbers.yaml`, then `uv run pytest -m unit tests/owner`.
- The points of the score: measure again first (`docs/owner/health-score.md`).
- A new kind of thing in the inbox: a query in `inbox.py`, a card in `owner/app/screens/Inbox.tsx`.
- WhatsApp messages that medoRa sends by itself: needs a business account. `messages.py` has the texts already.
