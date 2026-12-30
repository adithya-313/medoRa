# Sync speed on a real Windows computer

**The promise:** after the internet comes back, 95 of 100 waiting bills are in the cloud within 10 seconds, with 100 bills waiting at each of three
counters. **It is kept on this laptop**, in all three runs.

| | |
|---|---|
| When | 30 December 2026, commit `53b76ca` |
| Computer | The owner's laptop: Windows 11 Home 10.0.26300, AMD Ryzen 7 7445HS, 15.3 GB RAM, on power |
| Command | `uv run --frozen python -m tools.chaos.run --delay-bills 100 --program windows-app\drive.exe` |
| Program | `drive.exe` from the job "windows" on GitHub |

| Run | CPU load before | 95 of 100 bills in the cloud after | Limit | Data checks |
|---|---|---|---|---|
| 1 | 17.9% | 5.4 s | 10 s | all 8 ok |
| 2 | 19.3% | 6.2 s | 10 s | all 8 ok |
| 3 | 17.0% | 5.2 s | 10 s | all 8 ok |

## How it got there

Every row was measured on the same laptop. The limit, the seed and the way of measuring stayed the same.

| Commit | Runs | Why |
|---|---|---|
| `c094e5b` | 10.0, 10.5 and 12.6 s (laptop quiet); 11.7, 13.3 and 11.8 s (laptop busy) | Every bill needed more than 20 trips to the database, and a counter waited up to 5 s before it tried the internet again |
| `1794d4d` | 36.6, 36.7 and 37.8 s | Trips were sent in groups of small messages. The likely reason, seen in a copy of the situation but not checked on the laptop: something between Windows and Docker holds such groups back for 40 ms |
| `53b76ca` | 5.4, 6.2 and 5.2 s | Every trip is one message (`cloud/database/rows.py`), and the longest break is 2 s |

## What this does not show

- The three counters, the cloud and the database ran together on this one laptop. Three separate computers, a real shop network and a server far away
  were not measured.
- A computer with 4 GB of memory was not measured.

To change this: measure again on the owner's laptop after every change to `cloud/sync/`, `cloud/database/rows.py` or `desktop/src/sync/worker.ts`,
and replace the first table. `tests/showcase/test_phase8.py` reads the seconds of the three runs from it.
