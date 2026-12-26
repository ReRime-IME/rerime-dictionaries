# Monthly scheduler

A small program on a private server starts one dictionary update a month and renews the signed
channels. It only sends GitHub API requests: nothing is compiled on the server. Host addresses,
login accounts, credentials and deployment receipts must never be added to this repository,
workflow inputs, run names, artifacts or public logs.

## Behavior

- **When.** The update is due from the second Saturday of each month (UTC), the first time on
  2027-01-09. Upstream releases in between are ignored.
- **What.** The newest official upstream release that is at least seven days old, because
  upstream often corrects a release within days. Drafts and prereleases, including
  `dict-nightly`, never count. The choice is made once, so all profiles get the same release.
  Cloud code resolves the tag to a commit and never goes back to an older one.
- **Between updates.** A changed recipe or tool is published with the next monthly update, or
  earlier by a [manual dispatch](release-recovery.md#compatibility-profiles).
- **Renewal.** A daily channel check requests `renew` within ten days of expiry. Within three
  days it comes before a new build. Cloud code validates the signed channel; renewal reuses the
  package and keeps the last genuine upstream-check timestamp.
- **Failure.** A failed run is retried after six hours. After three failed updates the profile
  reports `gave-up` until the next month, and is still renewed. Three failed renewals report
  `blocked`. GitHub also opens an issue for every failed run.
- **No machine.** A run that GitHub dropped because no hosted machine took a queued job is not
  a failed attempt. It reports `no-runner` and is retried after three hours.
- **State.** One atomic state file and a lock prevent overlapping dispatches. A random request
  ID is saved before the POST; a timeout is reconciled against run names, never assumed to
  have failed. A dispatch that cannot be found after 24 hours blocks for review.
- **Timer.** systemd starts the program every 15 minutes to follow a pending run. With nothing
  pending it makes one request per profile a day.
- An empty state file is safe: nothing is due before the next monthly date.

## Compatibility profiles

The scheduler serves `wanxiang-ios-arm64-rime1161-v1`, `wanxiang-ios-arm64-rime1161-v2`
and `wanxiang-ios-arm64-rime1161-v4` (小鹤双拼) independently. Each has its own
`completed_period`, daily channel read (`channels/<profile>.json` on `channel`), renewal,
pending run, attempts, backoff and `blocked` state. One that is blocked does not stop the others.

- **One dispatch at a time.** Dispatch order is v1, v2, v4. Each later profile is
  dispatched on a later tick, after the earlier run is reconciled. The check jobs of
  all profiles read one shared package-revision counter. If they ran in parallel, two
  could pick the same revision, and the second promotion would fail with
  `release-profile-conflict`. Running them one after the other avoids this. A blocked
  profile's stale pending entry does not hold back the other profiles.
- **Inputs.** v1 dispatches send `operation`, `release_id` and `request_id`,
  as before. The workflow's default profile is v1. v2 and v4 dispatches add
  `profile=wanxiang-ios-arm64-rime1161-v2` or `profile=wanxiang-ios-arm64-rime1161-v4`.
- **Reconciliation.** Runs are correlated by the exact rendered `run-name`:
  `Dictionary <request_id>` for v1, `Dictionary <request_id> v2` for v2 and
  `Dictionary <request_id> v4` for v4.
- **Missing channel.** A 404 for a profile's channel file never breaks the other
  profiles. That profile reports `channel-missing` and is never bootstrapped or
  dispatched by the watcher. Its channel is read again daily. Bootstrapping a
  profile is an explicit manual dispatch
  ([publication and recovery](release-recovery.md#compatibility-profiles)).
  A transient channel read error reports `channel-error` and is retried on the next tick.
- **Output.** Each run prints one redacted line such as
  `{"event":"tick","profiles":{"v1":"unchanged","v2":"unchanged","v4":"dispatched"},"run_ids":{...}}`.
  The service exits non-zero when any profile reports `blocked`, `failed`,
  `gave-up`, `no-runner`, `credential-required`, `channel-missing` or `channel-error`. `waiting` means
  the profile has work queued behind another profile's dispatch.
- **State format.** `format_version` stays 1. v1 keeps its original top-level fields; v2 and
  v4 live in the `profiles` object, keyed by profile ID.

## Credentials

Production uses the GitHub App configuration described below. It has no scheduled
personal-token renewal requirement; installation tokens are minted automatically.
The following PAT instructions are retained only for historical rollback.

For that fallback, use a dedicated fine-grained GitHub token scoped to this repository, with Actions
read/write and automatically required metadata read. No contents-write permission,
SSH key, account password or dictionary signing key is needed by the watcher.
Use a finite expiry and record the renewal date in the private operations record.
The public script never prints tokens, HTTP response bodies, config or exception
messages that can contain connection details. GitHub still sees the source network
address of API connections; it is not written into the public repository.

Provision the token outside Git as `/etc/rerime-release-watch/github-token`, owned
by root with mode 0600 and parent mode 0700. systemd `LoadCredential` provides it
to the unprivileged dynamic service user. Do not put it in shell arguments, public
workflow inputs, unit environment values, or command history. Do not copy a broad
personal GitHub CLI credential to the server as a shortcut.

## Install, update and activate

`ops/setup-remote-builds.py` does this over SSH after its trial build has passed. To update
only the server, use `--skip-trial`. It copies `ops/` from `main` to a temporary directory and
runs `ops/activate.sh FULL_COMMIT_SHA` as root, which

1. stops when no GitHub credential is present, before changing anything;
2. stops the timer and waits for a run in progress;
3. installs a versioned directory and the units through `ops/install.sh`;
4. runs the read-only probe (`--probe`);
5. renames the state file of the former daily watcher to `state-daily-<time>.json`;
6. starts the program once and turns the timer on only if that succeeds.

The service has no inbound listener, no root runtime and no code auto-update. No DNS or
firewall change is required.

## Inspect and recover

Use `systemctl status rerime-release-watch.timer rerime-release-watch.service` and
`journalctl -u rerime-release-watch.service` privately. Inspect token expiry/access
when state holds `dispatch-access-or-input`; never print the token for debugging.
A blocked state is deliberately not retried indefinitely. Stop the timer, back up
state, verify the correlated GitHub run and current channel, repair the named issue,
and clear only the resolved `blocked`/pending fields. Never mark a release completed
without verifying its run outcome. Archive private state instead of erasing history.

Rollback: stop the timer, point `/opt/rerime-release-watch/current` at the previous directory in
`releases/`, put the state file that belongs to it back, and start the timer. Preserve public
immutable releases, the signed channel and private credentials.

## GitHub App authentication migration

Production uses a private organization GitHub App installed only on
`ReRime-IME/rerime-dictionaries`. Repository visibility, public Releases and anonymous
client downloads remain unchanged. App permissions are Actions read/write and
Metadata read only; webhooks and user OAuth are unnecessary.

Provision two root-owned 0600 files under the existing 0700 credential directory:

- `github-app.json`: `{"client_id":"APP_CLIENT_ID","installation_id":123}`
  (replace both placeholders with the registered App and verified installation).
- `github-app.pem`: the private RSA key downloaded from GitHub, never in Git.

Deploy the reviewed watcher code first. Stop the timer and finish any active service
run before installing `ops/github-app.conf` as
`/etc/systemd/system/rerime-release-watch.service.d/github-app.conf`. This resets
credential loading to those two files. Run `systemctl daemon-reload`, verify units,
and perform the App-authenticated dispatch/completion round trip before enabling
the timer again. Preserve existing state, package identity and prior PAT for rollback.
For a one-time authentication acceptance run, use a separate private state file and
then reconcile its run to completion; do not erase production release history.

The App private key has no automatic expiry. A short JWT is signed with system
OpenSSL; the installation token is requested with explicit repository and permission
limits, validated and cached only in process memory. Busy processes renew it before
expiry; idle ticks never sign or request tokens. A revoked/suspended App or invalid
credential fails visibly without silently reverting to a personal identity.
No key, JWT, token, raw API response or private installation metadata is logged.

Rollback: remove only the App service drop-in, reload systemd and restore the prior
reviewed code if needed. Existing personal-token credential remains available until
explicitly revoked; do not delete or revoke it as implicit cleanup.

Official contracts: [JWT signing](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app),
[installation tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app),
[private keys](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps).
