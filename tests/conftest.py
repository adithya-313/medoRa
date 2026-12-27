"""Root test configuration and plugin declarations."""

from pathlib import Path

from hypothesis import settings

pytest_plugins = ["pytester", "tests.support.tier_markers"]

# Hypothesis normally invents new examples on every run, which finds more. The mutation gate counts how many small bugs
# survive and compares the number with the last run. New examples would change that number by chance, so in mutmut's copy
# of the project ("mutants") the examples are always the same.
settings.register_profile("mutation", derandomize=True)
if Path.cwd().name == "mutants":
    settings.load_profile("mutation")
