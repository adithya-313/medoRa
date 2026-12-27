# What happens when two copies differ

Written before the code. `cloud/sync/` and `desktop/core/src/` follow these rules, and the chaos test checks them.

## The rules

| data | rule | example |
| --- | --- | --- |
| **stock and money** | both sides are kept, always. Nothing is overwritten | counter A sells 3 strips, counter B sells 2, the cloud receives 50. All three rows stay, and the stock is the sum |
| **products, prices, laws, recalls** | the cloud is right. A counter replaces its copy | the ban arrives, and the counter's old answer is gone |
| **name, phone and address of a customer** | the last change wins, for each customer as a whole. The change that loses stands in the audit log | counter A writes "Anu S", later counter B "Anu Suresh". "Anu Suresh" stays |
| **bill numbers** | never decided twice. Every counter has its own letter and its own row of numbers | K1A/2627/000001 and K1B/2627/000001 |

## The same event can arrive many times

Every counter numbers its events 1, 2, 3, ... without a gap. The cloud remembers the last number of every counter.

    arrives    last number    answer
    5          4              stored, the last number is now 5
    5          5              known already, nothing happens
    7          5              refused: "send 6 first"

So it does not matter how often something is sent, in which order, or by whom: the shop's own server may send the bills of another counter.

## What the cloud does with a sale that has already happened

The customer has left with the medicine. Refusing the bill would only hide the truth. So the cloud stores it and writes a **task for the
pharmacist** when something is wrong:

| task | when |
| --- | --- |
| `oversold` | two counters sold the last strip, or the pack was in the seller's hand although the stock said zero. The stock is negative until somebody has counted |
| `recalled_sold` | the batch was recalled while the counter was offline. The customer may have to be called |
| `banned_sold`, `prescription_missing` | a law had changed, and the counter did not know it yet |
| `prescription_reused` | the same prescription was used at two counters more often than the doctor allowed |
| `approved_off_duty` | the pharmacist had gone off duty on another computer |
| `parked` | the event could not be stored at all. It is kept whole, the events behind it go on, and it can be tried again |

What is **never** sold, also not without internet: expired, recalled and banned medicine, as far as the counter knows. (The
plan allows selling at zero stock without internet. That the pack must be in the seller's hand is our addition of 28 December 2026.)

## Clocks

The clock of a counter can be wrong. The time on a bill is the counter's time, because that is what is printed. The **order** of events never uses
it alone. Every event carries a hybrid logical clock: the computer's time, but never smaller than anything this counter has already seen, plus a
number for events within the same millisecond.

    counter A, clock 10:00:00, sends an event                 10:00:00.000 / 0
    counter B, clock wrong (09:55), has seen A's event        10:00:00.000 / 1     (not 09:55)

A clock that is far ahead must not pull all others with it: more than one minute ahead of the cloud's own time does not count.

## Stock on a counter

    stock = what the cloud says + every sale that the cloud has not seen yet

The cloud's answer says up to which event of every counter it has counted. A counter then leaves out exactly these events. So a sale is never
subtracted twice and never forgotten, whichever way it arrives first: from the cloud, or from the shop's own server.
