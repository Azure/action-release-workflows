# action-release-workflows

[![Latest Release](https://img.shields.io/github/v/release/Azure/action-release-workflows?label=Latest%20Release)](https://github.com/Azure/action-release-workflows/releases/latest)
[![GitHub License](https://img.shields.io/github/license/Azure/action-release-workflows)](LICENSE)
[![GitHub Issues](https://img.shields.io/github/issues/Azure/action-release-workflows)](https://github.com/Azure/action-release-workflows/issues)

Reusable GitHub Actions workflows for automated releases. Includes AI-powered version classification, signed commits, changelog generation, and release PR creation.

## Workflows

| Workflow | Trigger | Description |
|----------|---------|-------------|
| `release-proposal.yaml` | `workflow_call` | Reusable: scans merged PRs, classifies version bump via AI, creates a release PR |
| `release-proposal-dispatch.yaml` | Schedule (Mon 9am UTC) / `workflow_dispatch` | Thin wrapper that calls `release-proposal.yaml` for this repo |
| `release.yaml` | Push to `main` (CHANGELOG.md) / `workflow_dispatch` | Extracts changelog, creates GitHub release |
| `extract_changelog.yaml` | `workflow_call` | Reusable: parses CHANGELOG.md for version + body |
| `create_release.yaml` | `workflow_call` | Reusable: creates a GitHub release with tag |
| `check_signed_commits.yaml` | `workflow_call` | Reusable: verifies all PR commits are signed |
| `release_js_project.yaml` | `workflow_call` | Reusable: full JS project release (changelog, branch, release, major tag) |
| `create_js_branch.yaml` | `workflow_call` | Reusable: creates a release branch with built JS artifacts |
| `switch_js_branch.yaml` | `workflow_call` | Reusable: switches/creates a release branch (e.g. nightly) |
| `nightly_release.yaml` | `workflow_call` | Reusable: nightly release to `releases/nightly` branch |

## Release Proposal Workflow

The `release-proposal.yaml` workflow generates a **release PR for manual review** — it suggests a version bump with justification, but no release is created until a human reviews and merges the PR. Features:

- **AI-powered version suggestion** using [`actions/ai-inference`](https://github.com/actions/ai-inference) to analyze merged PRs and suggest `patch`, `minor`, or `major` bumps, with reasoning included in the PR body
- **Dependabot auto-detection** — if all merged PRs are from dependabot, automatically selects `patch`
- **Signed commits** — uses the GitHub API to create commits (automatically signed by GitHub)
- **CHANGELOG.md generation** — adds a new version entry with categorized PR links
- **package.json / package-lock.json version bumps** — detects and updates if present
- **Stale PR cleanup** — closes any existing release PRs before creating a new one

### Usage: Manual Dispatch

Trigger from the Actions tab or via CLI:

```bash
# Let AI decide the version bump
gh workflow run "Release Proposal"

# Override with a specific version type
gh workflow run "Release Proposal" -f version_type=minor

# Specify a custom changelog path
gh workflow run "Release Proposal" -f version_type=patch -f changelog_path=./docs/CHANGELOG.md
```

### Usage: Reusable Workflow

Call from your repository's workflow:

```yaml
name: Release Proposal

on:
  schedule:
    - cron: '0 9 * * 1'
  workflow_dispatch:
    inputs:
      version_type:
        description: 'Version bump type'
        required: false
        type: choice
        options:
          - ''
          - patch
          - minor
          - major
      changelog_path:
        description: 'Path to CHANGELOG.md'
        required: false
        default: './CHANGELOG.md'
        type: string

jobs:
  release-proposal:
    uses: Azure/action-release-workflows/.github/workflows/release-proposal.yaml@main
    with:
      version_type: ${{ inputs.version_type || '' }}
      changelog_path: ${{ inputs.changelog_path || './CHANGELOG.md' }}
    permissions:
      models: read
      contents: write
      pull-requests: write
```

### Inputs

| Input | Required | Default | Description |
|-------|----------|---------|-------------|
| `version_type` | No | `''` (AI decides) | Override version bump: `patch`, `minor`, or `major` |
| `changelog_path` | No | `./CHANGELOG.md` | Path to the changelog file |

### How It Works

1. Finds the latest `v*` tag and queries all PRs merged since then
2. Classifies PRs as dependabot vs non-dependabot
3. Determines version bump:
   - **Manual override** (`version_type` input) takes highest priority
   - **All dependabot** PRs = automatic `patch`
   - **Non-dependabot** PRs = AI inference via `actions/ai-inference` (falls back to `minor` if AI fails)
4. Computes new semver version
5. Updates `CHANGELOG.md` with categorized PR entries
6. Bumps `package.json` and `package-lock.json` (if they exist)
7. Creates a **signed commit** via the GitHub REST API (tree + blob + commit)
8. Opens a PR from `automated-release/v<version>` to `main` with version reasoning, source PRs, and bump justification for reviewer approval

### Permissions Required

```yaml
permissions:
  models: read        # For AI inference
  contents: write     # For creating branches and commits
  pull-requests: write # For creating PRs
```

## Other Reusable Workflows

### Extract Changelog

```yaml
jobs:
  changelog:
    uses: <owner>/<repo>/.github/workflows/extract_changelog.yaml@main
    with:
      changelogPath: ./CHANGELOG.md
```

**Outputs:** `version`, `body`, `prerelease`

### Create Release

```yaml
jobs:
  release:
    uses: <owner>/<repo>/.github/workflows/create_release.yaml@main
    with:
      branch: ${{ github.ref }}
      version: v1.2.3
      body: "Release notes here"
      prerelease: false
```

### Check Signed Commits

```yaml
jobs:
  signed:
    uses: <owner>/<repo>/.github/workflows/check_signed_commits.yaml@main
```

Verifies all commits in a PR are signed. Posts a comment listing unsigned commits if any are found.

### Optional release check

`release_js_project.yaml` can wait for a trusted test result between its existing
prepare and publish jobs. Default callers are unchanged and need no extra permissions.
To opt in after configuring the approved test integration:

```yaml
jobs:
  release:
    permissions:
      actions: read
      contents: write
      checks: read
    uses: Azure/action-release-workflows/.github/workflows/release_js_project.yaml@REVIEWED_COMMIT_SHA
    with:
      changelogPath: ./CHANGELOG.md
      checkName: '1ES private-cluster release gate'
      checkAppId: ${{ fromJSON(vars.PRIVATE_CLUSTER_GATE_APP_ID || '0') }}
```

The gate requires a stable release version, a named successful check from the
configured App on the built commit, and an unchanged release branch. Missing,
failed, cancelled, or newer pending results cannot publish. `checkTimeoutMinutes`
defaults to 90 and accepts 1 to 120. Version and major tags target the tested commit;
the opted-in major-tag update uses an expected-old-ref lease without deleting it first.

The approved integration must authorize the preparation job, automatically queue
ADO with a reviewed definition and the `releaseCandidateBranch`/`releaseCandidateCommit`,
and report against the candidate SHA, not `Build.SourceVersion`. This workflow
only waits; it does not queue ADO, grant Azure access, or recreate GitHub-issued
federation. Enforce queue/connection controls outside candidate YAML and keep the
current publisher until the complete integration is tested and ready to enable.

Run offline tests with `python3 -B -m unittest discover -s tests -v`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for details on how to contribute, the release process, and the CLA requirement.

## Trademarks

This project may contain trademarks or logos for projects, products, or services. Authorized use of Microsoft 
trademarks or logos is subject to and must follow 
[Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/en-us/legal/intellectualproperty/trademarks/usage/general).
Use of Microsoft trademarks or logos in modified versions of this project must not cause confusion or imply Microsoft sponsorship.
Any use of third-party trademarks or logos are subject to those third-party's policies.
