# ADR-014 criteria: how a supplier is scored

These rules were committed before anything was measured. They may not change afterwards.

## Question

A pharmacist orders from the supplier who will probably deliver in time, completely, and with a long expiry. Which way of scoring says best what a
supplier will do **next month**?

## Candidates

1. **v1**: 100 minus 15 points for every failure ever, as in medoRa v1. The baseline that has to be beaten.
2. **bayes**: rates of late, short and short-dated deliveries. Few orders are pulled towards the average of all suppliers, old orders count less, and
   30 days late weighs more than 1 day.
3. **boosted**: a gradient-boosted model (scikit-learn, HistGradientBoostingClassifier) with the same facts as features.

## Data

No shop uses medoRa yet, so there are no real deliveries. The data is simulated with a fixed seed: 60 suppliers, 40 shops, 24 months. Every supplier has
hidden habits that also change over time, some have few orders, and the simulation contains no formula of any candidate. **The result is therefore only
a first choice.** It has to be measured again as soon as there are 6 months of real orders from 10 shops.

The first 18 months are for learning, the last 6 for the comparison. Nobody sees a month before it is predicted.

## What is predicted

For every supplier and month with at least one order: is a delivery *bad*? Bad means at least 3 days late, or less than 90% of the units, or less than 6 months
until expiry. Each candidate gives a number from 0 to 1 per supplier and month, and every delivery of that month is compared with it.

v1 gives no probability. Its points are turned into one with a curve fitted on the first 18 months (logistic regression with one variable).

## Measured

- **AUC**: how often a bad delivery has a higher number than a good one. 0.5 is guessing.
- **Calibration error**: 10 groups of equal size; the average distance between the promised and the real share of bad deliveries.
- **AUC for new suppliers**: only suppliers with fewer than 10 earlier orders.
- Lines of code, and packages that the server would need.

## Hard rules

- H1 AUC at least 0.02 above v1.
- H2 calibration error at most 0.05.
- H3 the pharmacist can be told in one sentence why a supplier has this score.
- H4 a supplier without orders is "unknown", not "perfect".

## Decision rule

From the candidates that keep all hard rules, take the simplest (fewest packages, then fewest lines) whose AUC is at most 0.02 below the best one.
If no candidate keeps them, v1's formula is not used either: the screens show the plain rates and no score.
