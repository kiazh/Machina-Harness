# machina-receipts-gate GitHub Action

Composite action that verifies a **Work Receipt v0.1** bundle in CI against the
policy file read from the **PR base branch**, posts a row-by-row PR comment and
check run, and fails closed on any failed row or evidence gap.

- **Never** auto-merges, approves, pushes, tags, or releases.
- Policy is read from the base ref with fixed `git show <commit>:<path>` argv
  (no shell); a policy edited on the PR head is ignored.
- All GitHub writes use fixed `gh pr comment` / `gh api .../check-runs` argv
  with no shell interpolation of untrusted input.
- The receipt may come from `bundle-path`, `.machina/receipts/**`, or a PR
  comment posted by `machina receipt attach-pr`.

## Example workflow

```yaml
name: receipts-gate
on: pull_request
permissions:
  contents: read
  pull-requests: write
  checks: write
jobs:
  receipts:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - name: Machina Receipts Gate
        uses: kiazh/Machina-Harness/.github/actions/machina-receipts-gate@main
        with:
          policy-path: .machina/receipt-policy.json
          reexecute: "true"
```

## Policy file (committed on the base branch)

```json
{
  "name": "org-default",
  "allowed_provenance": ["runtime_bound", "observed_hook", "reexecuted"],
  "required_checks": ["pytest -q"],
  "test_edit_policy": "require_approval",
  "max_unsandboxed_actions": 2,
  "allowed_models": ["anthropic/*", "openai/*"],
  "allowed_routes": ["agent", "planner", "worker"],
  "skill_hashes": {"allowed": [], "revoked": []},
  "plugin_hashes": {"allowed": [], "revoked": []},
  "require_approval_for_consequential": true,
  "require_known_cost": false,
  "fail_on_gaps": true,
  "base_branch": "main"
}
```

Row statuses are `PASS`, `FAIL`, `WARN`, or `SKIP`. The overall gate is green
only when there are zero `FAIL` and zero `WARN` rows; warnings produce a
`review` outcome (non-zero exit, neutral check). See
[`spec/work-receipt-v0.1/SPEC.md`](../../../spec/work-receipt-v0.1/SPEC.md).
