# Contributing to SovranOS

Thank you for contributing to SovranOS!

## Repositories & Workflow

- **GitHub `main`** is the primary collaboration line (issues, PRs, reviews), synced with **Gitea `staging-dev`** (`https://git.sovransystems.com/Sovran_Systems/Sovran_SystemsOS`).
- Tested releases are promoted to **Gitea `stable`**, which backs published builds.
- AI tools (including Copilot and Arena.ai) are used alongside human review to build and maintain SovranOS.

## Submitting Changes

1. Fork & clone `https://github.com/sovransystems/SovranOS.git`, then create a feature branch (never push directly to `main`).
2. Keep PRs small and focused — one feature or fix per PR, with tests (`pytest -v tests/` && `node tests/update_review_test.js`).
3. **Write commit messages as release notes** (`scripts/release-stable.sh` builds release notes from commit history):
   - Prefixes: `feat:` (Added), `fix:` (Fixed), `security:` (Security), `docs:` (Documentation), `chore:`/`refactor:` (Changed); `test:`/`ci:`/`build:` are omitted.
   - Use the first body paragraph to briefly explain *why*.
4. Open a PR against `main` referencing the related issue (e.g., `Closes #123`).

## Security-Sensitive Changes

- Report vulnerabilities privately per [`SECURITY.md`](SECURITY.md).
- Pin upstream revisions and hashes (no floating refs), update [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) when importing code, and include regression tests.

Be respectful, honest about trade-offs, and build with integrity.
