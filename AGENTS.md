# release-ci maintenance

## Read first

- Read `README.md`, `VERSIONING.md`, and the affected workflow, composite action or script. Check Git status and preserve concurrent edits; do not reset, clean, stash, force-push, or switch branches without instruction.
- This public repository owns shared source-release automation and reproducible packaging. Caller products own their triggers, direct distribution and update policy.

## Release contracts

- Preserve canonical versions, immutable tags/releases, archive paths, checksum validation, deterministic packaging, and caller permissions. Document any intentional input/output or compatibility change.
- Keep each interface contract separate: legacy source-beta/promote workflows accept an explicitly selected candidate and digest; the opt-in fast_release coordinator permits automatic promotion after required checks. Both preserve exact candidate identity and original artifact bytes. See README and VERSIONING.
- Keep `automation-ref`, reusable workflow references and implementation action references pinned as documented. Changes here do not authorize updating or releasing downstream products.
- Verification with `publish: false` still runs the caller-provided command. Check its effects before running; do not dispatch release workflows, create tags/releases, or install packages just to validate documentation.
- Keep credentials, signing assets, generated archives and actual caller runtime data out of Git and logs.

## Validation and handoff

- Relevant local checks are `python3 -m unittest discover -s tests -v`, `bash -n scripts/source_release.sh scripts/source_beta.sh scripts/promote_source_beta.sh`, and `git diff --check`; see `.github/workflows/ci.yml`.
- Use temporary fixture repositories for tests, not real product releases. Respect explicit requests to skip CI/tests and report checks actually run.
- Update `README.md` for workflow usage and `VERSIONING.md` for version policy; do not maintain a second policy in this file. Handoff includes the exact commit, compatibility impact, actual checks, and any separately authorized rollout still pending.

## Delivery

- Open a topic PR against current `main`. Check the exact head, required `test` and resolved discussions before squash merge. Verify the resulting main run before upgrading callers.
- Retry only after checking the failed step and existing release state. Report the commit, checks, changed contract and rollback pin. Merging this repository does not publish a product.

## Issue 与验收

简单修改可直接提 PR。跨次跟进、待决策或需要实际体验的任务先开 Bug、Feature 或 Task，写清验收条件，关联组织私有 Project。公开内容必须脱敏。
优先级用 `priority:P0`、`priority:P1` 或 `priority:P2`，依赖决策、受阻或待体验时分别加 `needs:decision`、`blocked` 或 `needs:verification`。
需要体验时用 `Refs #编号` 关联 PR，保留 Issue 到验收通过再关闭。自动化通过只说明已完成对应检查。
