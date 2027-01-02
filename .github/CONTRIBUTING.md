# Contributing to osk-system

Thank you for your interest in contributing to `osk-system`.

Write issues and pull requests in English or Korean. Edit the Markdown freely, keeping headings in English and removing sections that don't apply.

The four governing documents under `_governance/` are maintained in Korean. See the [English summary](../public-docs/GOVERNANCE-SUMMARY.md) and the [guide to the file format](../public-docs/FORMAT.md) for background.

## Ways to Contribute

- **[Report a bug](https://github.com/lpaiu-cs/osk-system/issues/new?template=bug_report.md)** by describing the symptoms. Add steps to reproduce if you know them.
- **[Open a detailed issue](https://github.com/lpaiu-cs/osk-system/issues/new?template=issue.md)** to share an investigation and its scope. Include the root cause only if you know it.
- **[Propose a feature](https://github.com/lpaiu-cs/osk-system/issues/new?template=feature_request.md)** by describing the problem you want to solve.
- **Improve documentation or translations** for `README` and `public-docs/` guides (excluding `_governance/` governing documents).
- **Submit code fixes or harness adapters** via pull request.

Use `[Area] Summary` for issue titles, for example `[Search] Exact matches are missing`. For small documentation fixes, a blank issue or a direct PR is fine.
Keep vulnerability details private. See [SECURITY.md](SECURITY.md).

## Engine Changes

Follow the [engine code standard](../public-docs/CODE-STANDARD.md) (in Korean) and nearby conventions that agree with it. Keep the code clear and maintainable as you apply these rules.

Fix problems where they originate. Check other callers and existing data before removing a workaround. Share code when callers rely on the same rule. When behavior, names or call relationships change, update or remove stale comments in the affected functions and their callers.

## Development Setup

Install **Python 3.11+** and **Git**. See [public-docs/SETUP.md](../public-docs/SETUP.md) for platform details.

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

For manual CLI testing in PowerShell, run `.\osk-cli.cmd` from the vault root. To invoke the module directly, set `$env:PYTHONPATH = "_governance/_engine"` first, then run `.\.venv\Scripts\python.exe -m osk.cli`.

## Running Tests

Run the test scripts directly. **Do not use `pytest`.** The official runner collects `check()` failures and reports them at the end.

During development, run only the relevant test modules, **each in its own Python process**. Here is an example for setup changes.

```bash
# macOS / Linux
.venv/bin/python _governance/_engine/tests/test_setup.py
```

```powershell
# Windows
.\.venv\Scripts\python.exe _governance/_engine/tests/test_setup.py
```

- Start a new test file with `import private_tmp`. It gives the test an empty temporary folder and removes it at the end; leftovers make later runs slower.
- If the test writes many nodes, also `import fixed_engine` after adding the engine to `sys.path`. The engine otherwise rereads all of its files at every write.
- Register new engine files with `git add -N -- <new-file>` before checks that use Git's file list.
- Run [test_architecture.py](../_governance/_engine/tests/test_architecture.py) for engine code changes. Register new modules in `LAYERS` first.
- When moving or refactoring engine code, or changing MCP tools or `osk` CLI options, run [test_surface_snapshot.py](../_governance/_engine/tests/test_surface_snapshot.py).

A release candidate must pass the [release workflow](workflows/release.yml) on its `vX.Y-devel` branch before the release PR is merged. Ubuntu runs the full [regression suite](../_governance/_engine/tests/test_regression.py) and upgrade checks. Windows and macOS run everything that can differ by system. See [release verification](../public-docs/SETUP.md#정본-릴리스와-갱신) (in Korean) and the [CI workflow](workflows/ci.yml).

## Repository Conventions

- **Never commit personal vault data.** `00_Scope/`, `00_Domain/`, and `00_Person/` in this repository are empty skeletons for new instances. Do not commit personal notes, `_cited/`, `_ledger/`, transcripts, or secrets.
- **Discuss governing or large changes first.** Open an issue before submitting a PR that changes rules in the four governing documents (`Constitution.md`, `Bylaws.md`, `Mechanism.md`, `Workbench-Contract.md`) or introduces major architectural changes.
- **Separate public docs from local working notes.** Public documentation lives in `public-docs/`. Local working drafts and audits under `/docs/` or `/audits/` are gitignored.
- **Keep YAML frontmatter out of project guides.** OSK can mistake a guide starting with `---` for a knowledge node. GitHub uses frontmatter in the public repository's Markdown templates under `.github/ISSUE_TEMPLATE/`.
- **Regular `100644` file modes only.** Release attestation (`release.json`) requires standard `100644` blobs and rejects symlinks, submodules, and executable bits (`100755`), including on newly added scripts.

## Pull Request Process

1. Branch from the `vX.Y-devel` branch for your target release and open the PR against that same branch. `main` is reserved for release PRs (`vX.Y-devel` -> `main`).
2. For development PRs targeting `vX.Y-devel`, include `[skip ci]` in commit subjects. The CI workflow skips release PRs because the release workflow checks the same commit.
3. For a linked issue, use a title such as `Task #123: Restore exact matches` and start the description with `Related issue: #123`. Otherwise, use a short descriptive title and remove the issue line.
4. Review the entire diff, including AI-assisted changes. In the [PR template](PULL_REQUEST_TEMPLATE.md), explain the change and how you checked it.
5. When a PR resolves an issue, close the issue as completed immediately after merging the PR into the target `*-devel` branch. Verify that the issue is closed. If several PRs are needed, close it when the last required PR merges. Keep issues open when a PR only references them or leaves work or verification pending.

## Code of Conduct and License

By participating in this project, you agree to abide by the [Code of Conduct](CODE_OF_CONDUCT.md). All contributions are licensed under the [MIT License](../LICENSE).
