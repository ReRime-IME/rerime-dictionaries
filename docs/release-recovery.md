# Publication and recovery

`Public dictionaries` accepts explicit workflow dispatches. The private watcher
checks official upstream Releases daily and dispatches only a newly observed
Release, a bounded retry, or signed-channel renewal near expiry. GitHub cron and
automatic producer-push triggers are disabled. See [watcher operations](release-watcher.md)
for private service inspection, credential renewal and recovery.

## Compatibility profiles

The `profile` input selects `wanxiang-ios-arm64-rime1161-v1` (the default),
`wanxiang-ios-arm64-rime1161-v2` or `wanxiang-ios-arm64-rime1161-v4` (小鹤双拼). The
watcher releases and renews v1, v2 and v4, one dispatch at a time
([watcher operations](release-watcher.md#compatibility-profiles)). Until the watcher host
runs the three-profile code, v4 still needs a manual release after each upstream update
and a manual renewal within 30 days of signing. Each profile
has its own signed channel file (`channels/<profile>.json`), input identity (its
recipe lock), App build floor and workflow concurrency group. Package revisions are
shared across profiles: each run's check job takes the next free revision, so two
profiles dispatched together can pick the same one. Promotions of different
profiles are serialized, and a publisher never adopts a release whose body names
another profile. The watcher never bootstraps a profile whose channel is missing.
Manual v2 and v4 dispatches remain available for bootstrap and recovery.

**Dispatch manual runs one profile at a time.** Start the next profile only after the
previous run has finished. On 2026-11-09 (ReRime IME-567) v2 and v4 were dispatched
seconds apart. Both checks picked revision 56, v2 published it, and v4's promotion
stopped with `release-profile-conflict` before changing its channel. Recovery: dispatch
the failed profile again on its own; it takes the next revision (57). Nothing needs
cleaning up, and the failed run leaves no release.


```sh
gh workflow run dictionary.yml --repo ReRime-IME/rerime-dictionaries --ref main \
  -f profile=wanxiang-ios-arm64-rime1161-v2 -f operation=release
gh workflow run dictionary.yml --repo ReRime-IME/rerime-dictionaries --ref main \
  -f profile=wanxiang-ios-arm64-rime1161-v2 -f operation=renew
gh workflow run dictionary.yml --repo ReRime-IME/rerime-dictionaries --ref main \
  -f profile=wanxiang-ios-arm64-rime1161-v4 -f operation=release
gh workflow run dictionary.yml --repo ReRime-IME/rerime-dictionaries --ref main \
  -f profile=wanxiang-ios-arm64-rime1161-v4 -f operation=renew
```

Recovery below applies per profile: a missing channel only blocks a fresh check
when that same profile already has a published release.

## Releasing from a Mac

`scripts/local-release.py` runs the workflow's stages on a Mac, so a release does not
wait for a hosted runner. Building all three profiles takes a few minutes.

```sh
python3 scripts/local-release.py --check   # What is due, and days until each channel expires.
python3 scripts/local-release.py           # Check, build and test only.
RERIME_SIGNING_KEY_FILE=/path/to/key python3 scripts/local-release.py --publish
```

- It needs the locked Xcode, the locked iOS Simulator runtime and a signed-in `gh`.
  It creates its own Simulator and deletes it afterwards.
- It takes v4, v2 and v1 in turn, or only the profiles named. Unchanged dictionaries are
  not rebuilt; a release check more than a day after the last one renews the channel for
  another 30 days. So one `--publish` run a month keeps every channel valid.
- After publishing it starts `Dictionary mirrors`, which a local release does not trigger.
- `--publish` refuses a checkout that is not a clean, current `main`, a key file that
  others can read, and any cloud run that is still active: both paths take the next
  shared package revision. The promotion step, its key check and its anonymous
  download checks are the same as in the workflow.
- Results stay in `.build/local/<time>-<profile>/`.
- The watcher learns of a local release at its next successful cloud check, which then
  finds nothing to build.

## Checks and expiry

An unchanged input skips native compilation. The signed channel expires after
30 days; the watcher requests renewal within ten days of expiry without rebuilding
the existing package. Renewal preserves the last genuine upstream-check timestamp.
Older clients may consequently show their 72-hour freshness advisory during a quiet
upstream period; it does not invalidate installed dictionaries. Server polling does
not by itself update signed public metadata or claim a new dictionary release.

All jobs use the standard public-repository `xcode-27` runner (public preview).
The producer requires Xcode 27.1 (27A9275), arm64 and an existing iOS 27.0
iPhone from the explicit selector allowlist. An image
change that removes this combination fails qualification; it does not silently
approve another OS. Check/build jobs have read-only repository access. Only the
main-only `dictionary-release` environment provides the signing secret to the final
promotion step. No pull-request or fork event can publish.

The publisher creates a draft with a complete asset allowlist, verifies uploaded
sizes/digests, publishes an immutable release, downloads every asset anonymously,
and then advances the signed channel. Runtime and corresponding source archives,
manifest, qualification, consumer, resource and build receipts are retained together.
The channel branch is independent of main and advances without force updates.

For a failed check or build, inspect its failing stage, correct the named input or
tool issue, and dispatch again. The previous channel remains usable until its signed
expiry; installed dictionaries remain offline. A failed promotion can be rerun from
the same run while its check plan is under four hours old and artifacts remain
available (one-day artifact retention; a successful promotion deletes them at
once). Existing assets must match exactly; the
publisher never overwrites them. A fresh run refuses to conceal a published release
without an initial channel. If that occurs after the plan expires, inspect the
immutable release and receipts and prepare an explicitly reviewed recovery; do not
delete the release or fabricate a successful check timestamp.

For a channel race, reread the current authentic channel and start a fresh check.
After CDN readback timeout, inspect the recorded channel commit before retrying:
publication may already have succeeded. Do not force the branch backward. Restoring
older public content requires a new, higher package revision and a higher channel
sequence, or the client's local last-good recovery contract.

The dedicated Ed25519 key is kept outside the repository and in the restricted
GitHub environment. Only its public key is committed under `keys/`. Rotation requires
an App trust update before using the new key; remote metadata cannot introduce a
new trust root. Stop the workflow to pause future promotion while preserving all
published assets and current client installations.

A configured timer or HTTP dispatch response is not proof of completion. Record
the correlated successful cloud run and server reconciliation separately.
