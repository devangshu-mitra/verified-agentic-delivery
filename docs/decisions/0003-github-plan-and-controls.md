# 0003: GitHub plan and CI/CD controls (2026-09-25)

- Context: On GitHub Free, private repositories get no enforced rulesets or branch protection, CODEOWNERS is inert, and native secret scanning, code scanning, dependency review, and artifact attestations are unavailable. These fail silently.
- Decision:
  - Owner upgrades the account to GitHub Pro so rulesets apply to this private repo. Until then, `main` is not server-side protected.
  - GitHub-native scanners are replaced by open-source equivalents in CI: gitleaks (secrets), Semgrep (SAST), pip-audit (dependencies), zizmor (workflow security). Dependabot alerts and updates (free) stay on.
  - Every action is pinned to a full commit SHA (`scripts/pin_actions.py`); every job declares least-privilege permissions; checkouts do not persist credentials; Linux runners use harden-runner in audit mode.
  - Releases: release-please (semantic versioning, changelog) plus an SPDX SBOM and SHA256 checksums attached to each release.
  - Build provenance: **deferred**. Artifact attestations on private repos need GitHub Enterprise Cloud; keyless Sigstore signing would publish repo metadata to a public transparency log. Decision rule: enable attestations when the repo goes public or moves to Enterprise Cloud.
  - Signed commits: **pending** until the owner uploads an SSH signing key (`gh auth refresh -s admin:ssh_signing_key`); the ruleset then requires them.
  - Rulesets on `main` once Pro is active: pull request required (0 approvals while solo), required checks (ci, security, pr-title), linear history, no force pushes, no deletion.
- Consequences: CI minutes on private repos count against the plan; macOS (10x) and Windows (2x) run once per PR and in full nightly.
- Status: accepted
