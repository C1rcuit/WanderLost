# AGENTS.md

Guidance for AI coding agents — and human contributors — working in this
repository. These rules are the project's constitution: they are what keep
the codebase small, dependency-free, and safe to open-source. If a task
seems to require breaking one of them, stop and flag it instead of
improvising.

WanderLost is a self-hosted travel planner: pure Python standard library on
the server, vanilla HTML/CSS/JS on the client, JSON files for data.
**Zero third-party dependencies, no build step, no database.**

## Hard rules

- **Standard library only.** Do not add dependencies, package manifests
  (`requirements.txt`, `package.json`, …), vendored libraries, or build
  tooling. If a feature genuinely cannot be built with the standard
  library, say so rather than adding one.
- **Data lives outside this tree.** All user data sits in a data directory
  chosen at runtime (`DATA_DIR`). Never commit data files, and never point
  code or tests at a real data directory — tests use fixtures and temporary
  directories only.
- **No personal information** in code, comments, docs, tests, fixtures, or
  commit messages: no real names, email addresses, postal addresses, IP
  addresses, hostnames, or network details. Use example values
  (`example.com`, documentation IP ranges) and the fictional personas
  already established in the test suite (Ada, Grace).
- **Storage goes through the store layer.** Do not read or write data files
  ad hoc from HTTP handlers or feature code.
- **Match existing patterns** — endpoint style, authentication and
  same-origin checks, confirmation dialogs, error responses — instead of
  introducing new ones.

## Commands

Tests are tiered. Run from the repository root.

- **T0 — targeted:** the test file for the area you are changing, while
  iterating: `python3 -m unittest tests.test_<area>`
- **T1 — affected module and neighbours:** every test file listed for the
  changed modules in the TESTMAP of `docs/INDEX.md`:
  `python3 -m unittest tests.test_<a> tests.test_<b> …`
- **T2 — full suite:** `python3 -m unittest discover tests` — run **once**,
  at close-out, before calling work done.

## Documentation

- Read `docs/INDEX.md` first, then only the section a task names. Never
  read a docs file whole if a section suffices — grep for the heading.
- When behaviour changes, update the matching section in `docs/` in the
  same change.

## Working method

- Orient from `git log` / `git diff` and targeted searches. Avoid full-tree
  scans and whole-file reads of large files unless the task needs them.
- **Tests are the acceptance bar.** New behaviour needs new tests; a bug fix
  needs a regression test that fails without the fix.
- Keep changes minimal and inside the task's scope. Note follow-ups in your
  report rather than expanding the change silently.
- Commit messages: plain and factual, describing the change — and subject
  to the no-personal-information rule like everything else.
