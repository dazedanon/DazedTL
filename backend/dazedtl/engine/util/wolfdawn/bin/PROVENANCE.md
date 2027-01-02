# WolfDawn bundled binaries

Source: <https://gitgud.io/zero64801/wolfdawn>

`python -m util.wolfdawn.update_tools --refresh-all` builds both platform binaries from upstream `master` with DazedTL's fixes in [`patches/`](../patches) applied on top, in name order.
It records the upstream commit each platform was built from, and the patches applied, in [`.wolf_version.json`](../.wolf_version.json).

The patches are `git format-patch` files for fixes upstream does not have yet.
A refresh stops and keeps the bundled binaries when one no longer applies: delete a patch upstream has taken in, and rebase one that conflicts.

WolfDawn is MIT licensed, as declared by `license = "MIT"` in the upstream workspace `Cargo.toml`.
