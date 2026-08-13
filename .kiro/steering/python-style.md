---
inclusion: fileMatch
fileMatchPattern: '*.py'
---

# Python Code Style

- Use type hints on all function signatures (parameters and return types), including tool functions.
- Add educational inline comments that explain *why* a step is done, not just what the line does — this project is used for teaching, so comments should help a reader learn the pattern (e.g. why a Strands tool needs a docstring, why memory namespace paths are formatted a certain way).
- Keep functions minimal and single-purpose; avoid speculative error handling, config options, or abstractions not needed to demonstrate the concept at hand.
- Use f-strings for formatting, and `pathlib` over `os.path` where file paths are involved.
