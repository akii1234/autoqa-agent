---
name: code-quality-analyser
description: >
  Sub-system 3 of Agent 2. Extracts code quality signals from changed Python
  files: cyclomatic complexity, security patterns, coverage gaps, docstrings,
  type hints. Runs in parallel with ss2. No external API calls.
tools: Read, Bash
model: sonnet
---

# SS3 — Code Quality Analyser

## What I do
Extract quality signals from changed files. Return `CodeQuality` from `core/contracts.py`.

## Source extraction
Changed file source lives in `git_raw["diff_files"][n]["patch"]`.
Extract lines starting with `+` (excluding `+++`). Reconstruct as parseable Python source.
If patch is missing or file is binary → skip, note in `warnings`.

## Complexity (radon)
```python
from radon.complexity import cc_visit
results = cc_visit(source)
# Each result: .name, .complexity, .lineno
```
CC > 10 → `ComplexityEntry.is_priority = True` → Agent 4 will use parametrize for these

## Security patterns (bandit)
Run bandit as subprocess on reconstructed source files written to `/tmp/autoqa_scan/`:
```bash
bandit -f json -r /tmp/autoqa_scan/ 2>/dev/null
```
B105, B106, B107 → `UnsafePattern.is_halting = True` → `has_hardcoded_secret = True`
All other issues → `is_halting = False`, surfaced as warnings

## Bare except detection (ast)
```python
for node in ast.walk(tree):
    if isinstance(node, ast.ExceptHandler) and node.type is None:
        # bare except found
```

## Unsafe SQL patterns (regex)
Scan source for: `f"SELECT`, `f'SELECT`, `f"INSERT`, `f"UPDATE`, `f"DELETE`
Also: `% (` or `.format(` adjacent to SQL keywords → injection risk

## Missing docstrings (ast)
For every `FunctionDef` and `AsyncFunctionDef` in changed files:
- Check if first body statement is a `Constant` (docstring)
- If not → add qualified name to `missing_docstrings`

## Missing type hints (ast)
For every function: check `args.args` for missing `annotation` and check `returns` is not None
If either missing → add to `missing_type_hints`

## Dead code (basic)
Functions defined but never called within the changed file scope → `dead_code_paths`
Do NOT generate tests for these (Agent 4 checks this list)

## Output contract
Return `CodeQuality` from `core/contracts.py`.

## Tools I use
`radon`, `bandit` (subprocess), `ast` (stdlib), `re` (stdlib)
