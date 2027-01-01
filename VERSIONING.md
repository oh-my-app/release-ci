# Product versioning policy

These rules govern caller products and their version files. Consumers pin
release-ci itself by full commit SHA. Historical automation tags remain immutable.

## Compact candidates

`VERSION_SCHEME=compact` opts the automatic coordinator into `yyMMdd.x`.
The date is the Shanghai date at reservation. Each repository starts at `.1`
and increments the unpadded positive serial across days and years. Historical
four-part records and an unreleased source placeholder do not consume serials.
Under the publication lock, preparation checks all tag pages, the last candidate
and `.compact-reservation.json` on `release-state` before reserving the next
number. Failed and superseded requests consume their numbers. Never delete or
rewind that state. Retry a registered candidate in its original run, including
across midnight. The reservation records the run-specific initial commit,
merged parent and exact candidate before advancing the branch. A retry resumes
from those identities and reuses a matching open PR. A different head, changed
base during setup, closed PR or unverified intermediate merge stops preparation.

For `261229.1`, tags are `v261229.1-beta.<run_id>` and `v261229.1`. Promotion
retains the original bytes, manifest and number. miniTools uses `261229.1.0`
in its Apple short version and `20261229.1.<run_number>` for Sparkle.
This opt-in leaves all legacy interfaces and historical tags unchanged.

## Default CalVer

First-party continuously delivered projects use:

```text
YYYY.MM.DD.N
```

- `YYYY.MM.DD` is the release date in `Asia/Shanghai`.
- `N` is a positive, non-zero-padded integer scoped to one repository and day.
- The first release of a day is `.1`, followed by `.2`, `.3`, and so on.
- Repository version files and release assets omit the `v` prefix.
- Git tags add the prefix: `vYYYY.MM.DD.N`.

Do not use `.01`: Homebrew and RubyGems normalize `.1` and `.01` as the same
version, which makes upgrades ambiguous.

## Apple applications

For compact product versions, follow the mapping above and the caller's
release contract. For legacy calendar versions, App Store/TestFlight uses
`YYYY.MM.DD` with independent monotonic build numbers. Historical miniTools
releases use `YYYY.MM.DD.N` with an independent Sparkle build identity.

## Release invariants

- A version source is changed in the same commit as its release inputs.
- A release workflow validates the version before packaging. Verification with
  `publish: false` accepts an existing valid version without requiring today's
  date, packages twice, and never creates tags or releases.
- Tags and releases are never overwritten, renamed, or moved.
- Assets use deterministic names containing the project and full version.
- Direct installers consume the published version and verify the immutable asset checksum.
- A corrected release receives a new version; an incorrect historical release
  remains as an audit record.

## Transition

Historical versions without `.N` and historical semantic versions remain
valid records. Projects adopt this policy with a new compliant release; no
history rewrite is required.

## Candidate-first opt-in

Automatic candidates reserve a new date revision before building, including
unpublished/superseded candidates. GitHub run IDs identify immutable Beta attempts.
The formal Git tag targets the protected squash-merge commit whose Git tree is
identical to the tested candidate; the manifest preserves both source identities.
A successful automated validation replaces human approval only for opted-in callers.
