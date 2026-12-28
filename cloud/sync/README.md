# Sync: joining what happened without internet

Read first: `docs/sync/conflict-rules.md`.

```
counter --events 1, 2, 3--> events.py --bill.sold------> sales.py     stores the sale, writes tasks for the pharmacist
                               |     --contact.edited--> contacts.py  the last change wins
                               +-- cannot be stored? --> kept whole in parked_events
counter <--what is new------ changes.py
pharmacist ----------------> tasks.py
```

| file | what it does |
| --- | --- |
| `clock.py` | the hybrid clock that orders events of different computers |
| `sellers.py` | who sold? Checks the signature of the offline pass that came with the sale |
| `events.py` | takes every event exactly once |
| `ledger_hash.py` | one short text for all stock and money, to compare two copies |

An event is never refused because of its content. It is stored, or parked and shown to the pharmacist. The only answers that stop a counter are "send
number 6 first" and "try again later".
