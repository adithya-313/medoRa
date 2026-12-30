# ADR-015 criteria: how the owner's phone app is built

These rules were committed before anything was measured. They may not change afterwards.

## Question

Many owners of small shops have a cheap Android phone, little free storage and a slow connection. Which kind of app gets onto that phone with the least
trouble, still shows something without internet, and can be kept alive by a team as small as ours?

## Candidates

1. **pwa**: a web app that installs from the browser ("progressive web app"), with React, which the counter already uses (ADR-012)
2. **react_native**: React Native, the release build of its own template
3. **flutter**: Flutter, the release build of its own template

Each shows the same small home screen: today's sales, the comparison with last week, 14 bars for the hours and three lines with amounts. The two native apps are
built in GitHub Actions for the processor of cheap phones (armeabi-v7a), because that is the smallest file which such a phone can get.

## Measured

- M1 **install size**: what travels through the phone's connection until the app is there, in KB. PWA: all files of the first screen, compressed with gzip. Native:
  the installable file (APK).
- M2 **install friction**: the number of things a person has to do from a link in a message until the app is open, counted from the platform's documentation. A store
  account, a password and a "from unknown sources" setting each count as one.
- M3 **offline**: can the last numbers be shown without internet? yes or no, from the documentation, and for the PWA from a test.
- M4 **push notifications**: possible or not, and what it needs.
- M5 **effort**: lines of code of the small home screen that cannot be shared with the counter app, and the number of languages and build tools that are new for us.

The start time is **not** compared: it needs a real cheap phone, and we have none. It is a budget for the chosen one instead (below).

## Hard rules (failing one disqualifies)

- H1 M3 is yes.
- H2 M4 is possible on Android.
- H3 no payment and no approval by another company is needed before the first shop can use it.

## Decision rule

Among those that pass, the one with the smallest M1. If another one is within 20% of it, the one with the smaller M2 wins.

## Budget of the chosen app

On a phone that is slowed down like a cheap one (processor 6 times slower, "3G" of Chrome's developer tools: 400 kbit/s, 2 seconds until an answer):

| what | at most |
| --- | --- |
| everything that is needed for the first screen, compressed | 150 KB |
| first visit: something useful is on the screen | 8 s |
| opened again: the last known numbers are on the screen | 2 s |
| opened again: the fresh numbers are on the screen | 8 s |

The seconds only count from the owner's laptop. CI checks the size and that the seconds are not missed by far.
