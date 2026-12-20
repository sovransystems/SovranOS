## Summary

<!-- Describe what this PR changes and why. Remember: commit messages become the release notes (see CONTRIBUTING.md). -->

## Related Issue

<!-- Closes # -->

## Type of Change

- [ ] Bug fix (`fix:`)
- [ ] New feature (`feat:`)
- [ ] Security hardening or CVE fix (`security:`)
- [ ] Refactor / maintenance (`refactor:` / `chore:`)
- [ ] Documentation (`docs:`)

## Security & Threat-Model Impact

- [ ] No change to network exposure, permissions, or service isolation
- [ ] Changes exposure, permissions, or secrets (details explained below and reflected in `SECURITY.md`)

## Verification

- [ ] `pytest -v tests/` passes locally
- [ ] `node tests/update_review_test.js` passes locally
- [ ] Affected NixOS role(s) evaluate cleanly (`desktop` / `node` / `server_plus_desktop` / `iso`)
- [ ] Added or updated regression tests for this change
