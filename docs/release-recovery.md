# Publication and recovery

Dictionaries are built remotely and updated once a month. No step runs on a maintainer's
computer.

| Step | Where | Holds |
| --- | --- | --- |
| Start the monthly update, renew channels | The [scheduler](release-watcher.md) on a private server | A GitHub App key that can only start workflows here |
| Check inputs, take the next revision | GitHub, Linux | Nothing |
| Compile, qualify glyphs, consumer tests | [Codemagic](#the-codemagic-build), macOS with Xcode 27.1 | Nothing |
| Validate, sign, publish, advance the channel | GitHub, Linux | The signing key (`dictionary-release`) |

GitHub's own Macs are the manual fallback, because from 2026-12-08 most jobs that asked for
one were dropped unassigned. GitHub cron and push triggers stay off.

## The Codemagic build

The `build` job runs `ci/codemagic.py`. It starts the workflow in `codemagic.yaml` with the
check plan, waits up to 150 minutes, downloads one tar file and accepts only flat, plain files
from it. The Codemagic side, `ci/codemagic_build.py`, checks out the exact planned commit and
runs the same producer as every other path. Its result is untrusted: the promotion step checks
the file list, hashes and identities before the signing key is used. Codemagic never holds
that key.

- The API token is the secret `CODEMAGIC_TOKEN` in the environment `dictionary-build`, which
  only `main` can use. `CODEMAGIC_APP_ID` is a variable there.
- A personal account has 250 free Mac minutes a month (checked 2026-12-26). One update builds
  three profiles.
- Cancelling the GitHub run also cancels the Codemagic build.

**Set up, or replace the token.** The script asks for the token, stores it, runs a trial and
turns the scheduler on. It can be repeated; `--keep-token` uses the stored token, and
`--skip-server` and `--skip-trial` leave parts out.

```sh
python3 ops/setup-remote-builds.py
```

**Trial.** `operation=trial` rebuilds the upstream revision that is already published and
compares every file except the build receipt. It publishes nothing. Use it after a change to
the build machine, Xcode or the tools. A deliberate dictionary change makes files differ too;
the job summary names them.

```sh
gh workflow run dictionary.yml --repo ReRime-IME/rerime-dictionaries --ref main \
  -f operation=trial -f profile=wanxiang-ios-arm64-rime1161-v4
```

**When Codemagic is down,** add `-f builder=github` to any dispatch. It uses the `xcode-27`
runner, may be dropped after about 15 minutes without a machine, and can be started again.

## Compatibility profiles

The `profile` input selects `wanxiang-ios-arm64-rime1161-v1` (the default),
`wanxiang-ios-arm64-rime1161-v2` or `wanxiang-ios-arm64-rime1161-v4` (adds 小鹤双拼). A
workflow dispatch takes one. Each profile
has its own signed channel file (`channels/<profile>.json`), input identity (its
recipe lock), App build floor and workflow concurrency group. Package revisions are
shared across profiles: each run's check job takes the next free revision, so two
profiles dispatched together can pick the same one. Promotions of different
profiles are serialized, and a publisher never adopts a release whose body names
another profile. Manual v2 and v4 dispatches remain available for bootstrap and recovery.

**Dispatch workflow runs one profile at a time.** Start the next profile only after the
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

## The local script

`scripts/local-release.py` only reports by default: what is due, and the days until each
channel expires.

```sh
python3 scripts/local-release.py
```

It keeps one emergency use, when neither Codemagic nor GitHub can build and a channel is about
to expire. `--build-on-this-mac` compiles on this computer and keeps it busy for minutes; with
`--publish` it also publishes. Both need the maintainer's explicit decision. `--publish` alone
is refused, so an old scheduled command cannot start a local build.

- It needs the locked Xcode, the locked iOS Simulator runtime and a signed-in `gh`. It
  creates its own Simulator and deletes it afterwards.
- `--publish` refuses a checkout that is not a clean, current `main`, a key file that others
  can read, and any cloud run that is still active. `RERIME_SIGNING_KEY_FILE` names the key.
  The promotion checks are the same as in the workflow.
- It then starts `Dictionary mirrors`. Results stay in `.build/local/<time>-<profile>/`.

After an Xcode upgrade a build stops at its version check and publishes nothing. Update
`locks/engine.json` and `codemagic.yaml` together, then run a trial.

## Checks and expiry

An unchanged input skips native compilation. The signed channel expires after
30 days. A release check more than a day after the last one renews it without rebuilding
the existing package. If it does expire, Apps receive no updates until the next publish;
installed dictionaries keep working offline. Renewal preserves the last genuine upstream-check timestamp.
Older clients may consequently show their 72-hour freshness advisory during a quiet
upstream period; it does not invalidate installed dictionaries.

The check, publish and cleanup jobs use `ubuntu-latest`. The producer requires Xcode 27.1 (27A9275), arm64 and an existing iOS 27.0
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

A failed release or renewal opens the issue "Dictionary release needs attention", or adds a
comment to it. Close it once the channel is current again.

An accepted workflow dispatch is not proof of completion. Confirm the matching run
succeeded and that the channel names the new release.
