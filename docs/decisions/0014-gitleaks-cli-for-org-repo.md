# 0014: Run the gitleaks CLI, not gitleaks-action (2026-09-29)

- Context: The repo moved to the `Devangshu-Mitra-DM` organization. `gitleaks/gitleaks-action` requires a paid license key for organization repos, so the required `secrets` check fails before scanning (`missing gitleaks license`) on every pull request, including PR #12. The scanner itself (the gitleaks CLI, MIT) needs no license.
- Decision (owner, 2026-09-29):
  1. The `secrets` job downloads the gitleaks CLI release tarball, checks it against a sha256 pinned in the workflow, and runs `gitleaks git --redact --exit-code 1` over the full history. The version matches `.pre-commit-config.yaml` (v8.30.1). The job name, and so the required check `secrets`, is unchanged.
  2. The job drops `pull-requests: read`. Decision 0004 granted it only so the action could scope PR scans; a full-history scan needs `contents: read` alone. Decision 0004's `GITLEAKS_ENABLE_UPLOAD_ARTIFACT` setting goes with the action.
  3. No license is bought, and the scanner is not swapped (decision 0003 keeps gitleaks for secrets).
- Consequences: Any finding anywhere in history fails `secrets`, which is stricter than the action's PR-commit scope. Before this change the full history (71 commits) scanned clean locally, and a planted AWS key in a scratch repo failed the scan with exit 1. Bumping gitleaks means changing the version and sha256 here and in `.pre-commit-config.yaml` together. The workflow is a harness file, so this change needs the owner's signed approval (decision 0010).
- Status: accepted
