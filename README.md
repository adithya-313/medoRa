# medoRa

## Developer setup

1. Install project dependencies and sync the virtual environment:
   ```bash
   uv sync
   ```

2. Run the test suite:
   ```bash
   uv run pytest -p no:cacheprovider
   ```

3. Run the showcase of one phase, or of all of them (phase 0 needs the `v1-baseline-env` Docker image, phase 1
   needs Linux or WSL and also runs every night on GitHub):
   ```bash
   uv run python -m showcase run --phase 0
   uv run python -m showcase run --phase 1
   uv run python -m showcase run --phase 2
   uv run python -m showcase run --phase 3
   uv run python -m showcase run --phase 4
   uv run python -m showcase run --phase 5
   uv run python -m showcase run --phase 6
   uv run python -m showcase run --phase 8
   uv run python -m showcase run --phase 9
   uv run python -m showcase run --all
   ```

4. Install JavaScript dependencies and run TypeScript/ESLint checks:
   ```bash
   npm ci
   npm run typecheck
   npm run lint
   ```

> [!NOTE]
> `requirements-dev.txt` is kept only for the Phase 0 v1 container (`tools/phase0/run_v1_suite.py` and `run_v1_suite_docker.py`) and is not used for local development tooling.

## Test tiers

Every test must declare exactly one tier marker:

- `unit`: no Docker, network or services (local temp files and local git allowed)
- `integration`: needs real services started in Docker
- `e2e`: full user flow across apps
- `chaos`: fault injection
- `bench`: timing measurement, numbers valid only on the owner's laptop

Run specific tiers:

```bash
uv run pytest -m unit
uv run pytest -m integration
```
(Note: `uv run pytest -m integration` needs Docker running.)

## Mutation testing

Mutation testing makes small deliberate bugs in the code and checks that the unit tests notice them. It runs
every night on GitHub (`.github/workflows/nightly.yml`). The tool and the minimum score were chosen in
[ADR-003](docs/adr/ADR-003-mutation-tool.md).

mutmut needs Linux, so on Windows run it inside WSL:

```bash
uv sync --group mutation
uv run --group mutation python -m tools.ci.mutation_gate
```

If a surviving mutant is harmless (for example, only the wording of an error message changed), accept it with
`--write-baseline`. That edits `tools/ci/mutation_baseline.json`, which always needs human review.
