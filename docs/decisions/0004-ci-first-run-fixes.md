# 0004: First CI run fixes and main ruleset as code (2026-09-27)

- Context: The first runs of the pinned workflows exposed three setup gaps. gitleaks scanned clean but failed uploading its SARIF artifact because the account's Actions artifact storage quota was full; on pull requests it also needed to list the PR's commits; release-please could not open its release PR because the repo does not allow Actions to create pull requests.
- Decision:
  - gitleaks runs with `GITLEAKS_ENABLE_UPLOAD_ARTIFACT: "false"`. Nothing consumes the SARIF artifact on this plan, and account-wide storage must not decide whether a secret scan passes. Findings still fail the job.
  - The `secrets` job gets `pull-requests: read` (read-only) so gitleaks can scope PR scans.
  - The repo setting "Allow GitHub Actions to create and approve pull requests" is turned on by the owner, with default workflow permissions left at read.
  - The `main` ruleset from 0003 is kept as code in `.github/rulesets/main.json` so it can be re-applied and reviewed. Required checks are the jobs that run on every PR: the three Linux `verify` jobs, `secrets`, `code-and-deps`, and `conventional-commit`. macOS and Windows run nightly only, so they are not required.
- Consequences: A scan failure caused by infrastructure is distinguishable from a finding. Least-privilege permissions must be tested on every trigger type (push and pull_request take different code paths in the same action).
- Status: accepted
