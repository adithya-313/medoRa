# Criteria: how the Shop Health Score is weighted

These rules were committed before anything was measured. They may not change afterwards.

## Question

The score goes from 0 to 900 and has four parts: following the law, little waste, medicine in stock, and money. **How many points should each part have**, so that a
better score really means that less goes wrong in the next month?

## Candidates

1. **equal**: 225 points each. The simplest one.
2. **drawn**: 250 law, 200 money, 225 stock, 225 waste, as in the first drawing of the screen. Nobody had measured these.
3. **fitted**: learned from the first months of the data. Rounded to 25 points; every part keeps at least 100, so that no part of the shop disappears from the page.

## Data

No shop uses medoRa yet, so there are no real outcomes. 300 shops and 18 months are simulated with a fixed seed. Every shop has hidden habits which change slowly; the four parts
and the outcomes both come from the habits, with noise, and not from each other. The first 12 months are for learning, the last 6 for the comparison.

**The result is therefore only a first choice, and the app says "provisional" next to the score.** It has to be measured again as soon as there are 6 months of 10 real shops.
A simulation cannot prove that the score works in reality; it can only show that the calculation is able to find such a connection, and that one weighting is not clearly worse.

## What is predicted

From the score of one month, for the next month:

- **expiry loss** as a share of the sales
- **inspection**: is something found, yes or no
- **leaving**: does the shop stop using medoRa, yes or no

## Measured

The rank correlation (Spearman) between score and outcome, for each of the three. It is -1 if a higher score always means less of the bad thing, and 0 if the score says nothing.

## Hard rules

- H1 each of the three correlations is at or below -0.10.
- H2 every point can be traced to the numbers it is made from.
- H3 a shop with less than 14 days of sales has no score, not a bad one.

## Decision rule

Of the candidates that keep all hard rules, the simplest one in the order of the list, unless a later one is better by at least 0.02 in the average of the three correlations. If no
candidate keeps them, no score is shown.
