# release-ci

`omcli` and `miniTools` use the candidate-first coordinator to publish directly
through GitHub Releases. Each product owns its triggers, installer and update
policy. This repository owns the version contract, reproducible source packaging
and promotion of verified artifacts. Neither product depends on a tap update.

Pin the coordinator by reviewed full commit SHA. When upgrading, review the
changes since the caller's current pin, update every checkout in that caller
in one PR, and run its release regression tests. Keep the previous SHA for
rollback. Existing candidates retain their original workflow and artifact identity.

## Choose an interface

- `scripts/fast_release.py`: opted-in candidate-first automation for omcli and miniTools. Packaging and checks run in parallel; passing required checks permits automatic promotion without human approval. See [automatic releases](#candidate-first-automatic-releases).
- `source-beta.yml` and `promote-source-beta.yml`: existing caller-selected candidate/digest contract, retained for callers using that API.
- `source-release.yml`: existing direct source-release interface; its example below is not the automatic product release trigger.

A contract describes its own interface only. Do not apply legacy approval or signed-tag requirements to the opt-in coordinator, or silently migrate other callers.

## Explicit candidate beta and promotion (legacy interface)

`source-beta.yml` packages an exact caller commit as an immutable prerelease
`vVERSION-beta.N`. It runs the caller's validation command, builds the archive
twice, and publishes only when both byte streams match. The archive keeps the
canonical stable `VERSION`; the beta suffix identifies the candidate Release,
not a different payload version. Its workflow outputs the immutable tag and
archive SHA-256; both values form the approval identity passed to promotion.

`promote-source-beta.yml` accepts only an explicitly selected beta tag and the
SHA-256 recorded when that candidate was approved. It reads the repository's
default branch through the GitHub API, fetches its current remote head, and
requires the candidate commit to be its ancestor. It downloads the candidate
archive and checksum, verifies their names, candidate checksum, approved
digest, paths and embedded `VERSION`, then attaches those exact bytes to `vVERSION`.
Promotion never rebuilds or replaces an existing stable Release.

Both reusable workflows require `automation-ref`, the same immutable release-ci
commit used after `@` in the caller. This lets the workflow check out its helper
scripts without using a moving branch. Adopt a reviewed, tested commit by updating
both pins together. No separate release-ci tag or Release is needed.

Mark Beta Releases as prereleases so GitHub `releases/latest` and stable
updaters continue to select stable Releases only.

Maintenance starts with [AGENTS.md](AGENTS.md), this README and
[VERSIONING.md](VERSIONING.md). This repository owns the shared release contracts.

## Default release contract

- Canonical versions use `YYYY.MM.DD.N`, without a leading `v`.
- Git tags use `vYYYY.MM.DD.N`.
- `N` starts at `1` for each repository and date and is never zero-padded.
- A release date is interpreted in `Asia/Shanghai` and must equal the current
  release date.
- Existing historical tags are immutable and are never renamed or moved.
- Release archives and SHA-256 files are generated reproducibly.

See [VERSIONING.md](VERSIONING.md) for the complete policy.

## Reusable workflow

Call `.github/workflows/source-release.yml` at an immutable commit SHA. The
caller owns its triggers and grants `contents: write`; the called workflow
cannot elevate caller permissions.

```yaml
jobs:
  release:
    permissions:
      contents: write
    uses: oh-my-app/release-ci/.github/workflows/source-release.yml@COMMIT_SHA
    with:
      runner: macos-15-intel
      project-name: example
      version-file: VERSION
      validate-command: ./tests/test.sh
      package-paths: |
        VERSION
        LICENSE
        example
```

The implementation action used by the reusable workflow is independently
pinned to a full commit SHA.

## Verification without publishing

The reusable workflow accepts `publish` as a boolean, defaulting to `true` for
existing callers. Pass `publish: false` to validate the existing version, run
the project's validation command, and create two archives whose bytes must
match. This mode skips today's-release-date and already-published checks and
does not create tags or releases. It leaves `VERSION` unchanged and writes the
archive and checksum under `dist/` in the caller checkout.

A manual caller can default to verification while preserving automatic source
releases on push:

```yaml
on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      publish:
        description: Publish a new release
        type: boolean
        default: false

jobs:
  release:
    permissions:
      contents: write
    uses: oh-my-app/release-ci/.github/workflows/source-release.yml@COMMIT_SHA
    with:
      publish: ${{ github.event_name == 'push' || inputs.publish == true }}
      # Supply the project inputs shown above.
```

The composite action accepts only the exact strings `"true"` and `"false"`;
invalid values fail before validation or publishing. Its `tag` output is the
derived tag name, including in verification mode where no tag is created.
Verification still executes the caller-provided validation command, which must
itself be suitable for running without publishing.

## Migration and immutable references

This repository is now `oh-my-app/release-ci` (previously `oh-my-infra/brew-ci`). Update
callers to the new repository and the full commit SHA for this release. Old
workflow versions contain the previous owner in their nested action reference;
changing only the caller's owner while keeping an old workflow SHA is not
sufficient. Historical tags and releases remain unchanged, and rerunning
historical workflows with the old repository name is not supported.

The full commit SHA identifies the automation version. Preserve historical
signed tags and Releases. Keep the workflow SHA and its independently pinned
implementation action SHA immutable. Product tags follow the caller contract.

## Local maintenance checks

See [AGENTS.md](AGENTS.md) for maintenance and release boundaries. The local
checks used by `.github/workflows/ci.yml` are:

```sh
python3 -m unittest discover -s tests -v
bash -n scripts/source_release.sh
bash -n scripts/source_beta.sh
bash -n scripts/promote_source_beta.sh
git diff --check
```

These checks run on Ubuntu without publishing a product or creating a release
tag. New commits supersede earlier checks on the same PR. Product release
workflows keep their caller-selected runners.

## Candidate-first automatic releases

`scripts/fast_release.py` is an opt-in coordinator used by omcli and miniTools.
Trusted default-branch workflows create an isolated version candidate PR from a
same-repository writer's requested source. Packaging and quality checks run in
parallel; Beta publication does not wait for tests. Successful checks permit a
protected squash merge and promotion of the downloaded Beta bytes, never a rebuild.
The merged Git tree must equal the tested candidate tree.

A serialized `release-state` branch reserves versions and records the latest
candidate. Source PR changes and newer registered candidates invalidate old
publication. Preparation, Beta feed writes, and final promotion share a publication
lock; compute jobs remain parallel. Every candidate has an immutable manifest,
commit, tree, run identity and SHA-256. Reruns retain the same identity.

Callers retain required branch checks and Apple signing/notarization/Sparkle policy.
Automatic Git tags are immutable references to the verified merge commit; tag
signing is not required by this opt-in pipeline and no extra signing key is used.
Existing release workflows retain their contracts for callers that have not opted in.
Tests use isolated fixtures and mocked APIs.

To opt into [compact versions](VERSIONING.md#compact-candidates), pin all steps
to the same reviewed revision and set `VERSION_SCHEME=compact` on `prepare`.
Pass its unchanged `metadata` as `RELEASE_JSON` to all later steps. `version`
is `yyMMdd.x` for both products. Only the Apple plist receives a trailing `.0`.
Use `20${version}.${GITHUB_RUN_NUMBER}` for the Sparkle build number.

### Verify a published compact release

Protect exactly `refs/heads/release-state` against deletion and non-fast-forward
updates. Allow fast-forward writes so the coordinator can append reservations.
Keep the same publication lock through promotion, any production Sentry step
and the final verification step. Grant the trusted promotion job `statuses: write`
in addition to `contents: write` and `pull-requests: write`. It runs the pinned
coordinator with the original `RELEASE_JSON`, `RELEASE_POLICY` and `GH_TOKEN`.
Pass the required candidate test status name for the product.

```sh
python3 .release-automation/scripts/verify_release.py --test-context test --apply
```

The verifier checks both candidate statuses against this run, the merged bot PR,
the squash parent and tree, both tags and the uploaded file digests. It adds a
separate `Release verification` status on the final merge and a job summary.
Only the matching `release/auto-<run_id>` head can be removed. The server checks
its expected commit during deletion. A missing branch is fine. A moved branch,
newer reservation or incomplete evidence stops cleanup. Retry the original failed
job after checking the evidence. Promotion can resume after publishing the stable
files without overwriting them or allocating a new version.

Omit `--apply` for read-only verification. Outside Actions, add `--backfill` and
use the current released metadata and original policy with read access to the
successful run. Inspect the result before adding `--apply` to record a clearly
marked backfill and remove the matching ref. Do this while publication is idle.
Neither mode reruns builds, creates releases or changes required CI statuses.

### Product policy

New coordinator pins require `RELEASE_POLICY` in every job that prepares,
verifies or publishes a package. Declare it as literal JSON in the trusted
workflow. Do not load settings from a candidate, an artifact or an event input.
Use an explicit repository identity, product name, version file and a regular
expression that fully matches eligible source paths. For example,

```yaml
env:
  RELEASE_POLICY: >-
    {"repository":"example/demo","product":"demo","version_file":"VERSION",
     "archive":"binary-tar","binaries":["demo"],"allowed_source":"cmd/[a-z]+[.]go"}
```

`binary-tar` checks the embedded version and the exact list of executable
files under `bin/`. `sparkle-zip` updates the Apple plist and uploads both
appcasts. Products own native validation and signing. Existing pins retain
their old contracts. Migrate all coordinator and Sentry steps in one PR.
The three source workflows remain independent of this setting.

Set `CANDIDATE_SKIP_PR_CI=1` on `prepare` only when the caller runs **all**
required checks on the exact candidate and reports required statuses itself.
This adds `[skip ci]` solely to the generated version commit to avoid duplicate
approval requests from bot-created PRs. The squash title remains unchanged.
Without this opt-in the original candidate message is preserved. Verify branch
rules before opting in, since skipped checks may remain pending.

### Protected requests

Set `PRODUCT`, `PROTECTED_RELEASE_REQUEST=1` and `VERSION_SCHEME=compact`
in the trusted default-branch `beta.yml` prepare step.
Use `pull_request_target` with **only** `types: [labeled]` and keep
`workflow_dispatch` for exact same-repository branch heads. Filter non-release labels, drafts,
forks, candidates and non-default bases before taking the publication lock.
Prepare uses only the pinned coordinator and GitHub metadata.

The writer adding `release` authorizes the head in that event. A new push needs
a fresh label action. The coordinator checks the workflow ref and SHA, sender,
unique live PR and requested head before allocating a candidate. It rechecks
the source, label, writer and candidate before signing and publishing. Retry a
registered request in its original run.

For a source other than the default head, only non-executable regular files
matching the product's `allowed_source` pattern may differ. Both the source and merged parent must pass the full
tree comparison. Review and merge build inputs, dependencies and workflow
changes first, then dispatch the default head. Run candidate tests on an
isolated read-only runner without secrets. Report their result in a separate
trusted job without a product checkout. Signing jobs must never run tests,
launch candidate executables or consume artifacts supplied by a PR.

### Optional Sentry release tracking

Pin the checkout of release-ci to a reviewed full commit SHA. In the same serialized
publication jobs, after `fast_release.py beta` and `fast_release.py promote`
respectively, run the matching command once.

```sh
python3 .release-automation/scripts/sentry_release.py staging
python3 .release-automation/scripts/sentry_release.py production
```

Keep `GH_TOKEN` (contents and PR read), `GITHUB_REPOSITORY` and `RELEASE_JSON`
from the coordinator. Pass `SENTRY_ORG`, `SENTRY_PROJECT`, the exact runtime
`SENTRY_RELEASE` including the product version (optional Apple `.0`), and step-scoped
`SENTRY_AUTH_TOKEN` from Actions secrets. Missing token skips all work. The
runner needs Python 3, gh and npm. The helper installs `@sentry/cli@2.58.6`
in a temporary directory without passing either token to npm.

Staging uses the verified Beta tag. Production verifies the stable tag against
the merged PR, release state and tested tree, then associates the merge and
candidate SHAs with the caller repository on Sentry SaaS. A replay checks
existing deploys by release and environment. The publication lock serializes
the read and create steps. A failed verification exits nonzero and is safe to
retry in the same run. The helper never publishes or modifies GitHub assets,
tags or PRs. Existing callers are unchanged until they opt in.

## CodeQL security gate

Call `oh-my-app/release-ci/actions/codeql-gate` at a reviewed full SHA after
`github/codeql-action/analyze`. Pass its `sarif-output` directory as `results`.
The action reads only local SARIF, needs no token and fails on missing evidence
or an emitted security finding scored 7.0 or higher. It checks the whole scan,
including pre-existing findings. Run it for every required language on both
ordinary PRs and exact release candidates. Keep optional scheduled scans
separate from required PR checks.
