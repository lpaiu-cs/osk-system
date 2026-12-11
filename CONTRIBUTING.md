# Contributing to osk-system

Thank you for your interest in contributing to `osk-system`.

Both English and Korean are welcome in issues and pull requests.

The four governing documents under `_governance/` (`Constitution.md`, `Bylaws.md`, `Mechanism.md`, `Workbench-Contract.md`) are intentionally maintained in **Korean only** so that release attestation hashes (`release.json`) are not duplicated across parallel translations. For English orientation and operational guides, see [README.md](README.md), [docs/GETTING-STARTED.md](docs/GETTING-STARTED.md), [docs/INSTALL-AGENT.md](docs/INSTALL-AGENT.md), [docs/OPERATE-AGENT.md](docs/OPERATE-AGENT.md), [docs/OPERATING.md](docs/OPERATING.md), [docs/FORMAT.md](docs/FORMAT.md), and [docs/GOVERNANCE-SUMMARY.md](docs/GOVERNANCE-SUMMARY.md).

## Ways to Contribute

- **Report bugs** using the [Bug Report](https://github.com/lpaiu-cs/osk-system/issues/new?template=bug_report.yml) form (use a blank issue or direct PR for small documentation typos).
- **Propose features or improvements** using the [Feature Request](https://github.com/lpaiu-cs/osk-system/issues/new?template=feature_request.yml) form.
- **Improve documentation or translations** for `README` and `docs/` guides (excluding `_governance/` governing documents).
- **Submit code fixes or harness adapters** via pull request.

For security vulnerabilities, follow [SECURITY.md](SECURITY.md) instead of opening a public issue.

## Development Setup

Requirements: **Python 3.11+** and **Git**. See [docs/SETUP.md](docs/SETUP.md) for platform details.

**macOS / Linux:**

```bash
git clone https://github.com/lpaiu-cs/osk-system.git
cd osk-system
python3 -m venv .venv
.venv/bin/python -m pip install -r _governance/_engine/requirements.txt -c _governance/_engine/constraints.txt
```

**Windows (PowerShell):**

```powershell
git clone https://github.com/lpaiu-cs/osk-system.git
cd osk-system
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r _governance/_engine/requirements.txt -c _governance/_engine/constraints.txt
```

For manual CLI testing on Windows, run `.\osk-cli.cmd` from the vault root, or invoke the module directly with `PYTHONPATH=_governance/_engine` and `.\.venv\Scripts\python.exe -m osk.cli` (or `-m osk.update`).

## Running Tests

**Do not use `pytest`.** The regression runner uses custom `check()` assertions that collect failures and exit non-zero at the end, which `pytest` swallows.

**Everyday development:** Run only the relevant test modules directly, **each in its own Python process** (do not combine multiple test modules in one process — `test_integration` uses the repository itself as a vault):

```bash
# macOS / Linux
.venv/bin/python _governance/_engine/tests/test_setup.py
```

```powershell
# Windows
.\.venv\Scripts\python.exe _governance/_engine/tests/test_setup.py
```

**When adding new engine files:** Register them with Git before running regression checks (`git add -N -- <new-file>`), then run the full regression suite.

**Full regression suite (release PRs or cross-cutting changes):**

```bash
# macOS / Linux
.venv/bin/python _governance/_engine/tests/test_regression.py
```

```powershell
# Windows
.\.venv\Scripts\python.exe _governance/_engine/tests/test_regression.py
```

If your changes touch `osk.update` or upgrade paths, also verify the full upgrade matrix with `OSK_MATRIX=full`.

**CI behavior:** `.github/workflows/ci.yml` runs the regression suite on Python 3.11 across Windows and Linux (blocking) and macOS (non-blocking). Full CI triggers on PRs to `main` and pushes to `main` (normal PRs targeting `vX.Y-devel` do not trigger full CI).

## Repository Conventions

- **Never commit personal vault data.** `00_Scope/`, `00_Domain/`, and `00_Person/` in this repository are empty skeletons for new instances. Do not commit personal notes, `_cited/`, `_ledger/`, transcripts, or secrets.
- **Discuss governing or large changes first.** Open an issue before submitting a PR that changes rules in the four governing documents (`Constitution.md`, `Bylaws.md`, `Mechanism.md`, `Workbench-Contract.md`) or introduces major architectural changes.
- **Do not use YAML frontmatter in non-node Markdown files.** Any `.md` file outside `_governance/` starting with `---` fails `layout_violations` and `publish.guard_knowledge` as a leaked knowledge node. Use `.yml` Issue Forms under `.github/ISSUE_TEMPLATE/`.
- **Regular `100644` file modes only.** Release attestation (`release.json`) requires standard `100644` blobs and rejects symlinks, submodules, and executable bits (`100755`), including on newly added scripts.
- **AI-assisted pull requests.** Using AI coding agents is fine, as long as you understand every change, verify it locally, and keep PRs small and focused.

## Pull Request Process

1. Fork the repository and branch from the active development branch (`vX.Y-devel`), targeting that same `vX.Y-devel` branch in your PR. `main` is reserved for release PRs (`vX.Y-devel` -> `main`).
2. For normal development PRs targeting `vX.Y-devel`, include `[skip ci]` in commit subjects (omit `[skip ci]` on release PRs).
3. Keep changes focused and small, run the relevant tests locally, and confirm there are no unintended changes to `release.json` or skeleton directories.
4. Fill out the PR template with why the change is needed and how you verified it.

## Code of Conduct and License

By participating in this project, you agree to abide by the [Code of Conduct](CODE_OF_CONDUCT.md). All contributions are licensed under the [MIT License](LICENSE).
