#!/usr/bin/env python3
"""Private outbound-only scheduler: one dictionary update a month, and channel renewals.

It only asks GitHub to run the workflow. Nothing is compiled here. Never prints config,
tokens or HTTP bodies."""
import argparse
import base64
import fcntl
import json
import os
import re
import time
import subprocess
from datetime import datetime, timedelta, timezone
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO = 'ReRime-IME/rerime-dictionaries'
UPSTREAM = 'amzxyz/rime-wanxiang'
WORKFLOW = f'repos/{REPO}/actions/workflows/dictionary.yml'
DAY = 86400
V1 = 'wanxiang-ios-arm64-rime1161-v1'
V2 = 'wanxiang-ios-arm64-rime1161-v2'
V4 = 'wanxiang-ios-arm64-rime1161-v4'
# Dispatch order. Profiles are dispatched one at a time: check jobs of different
# profiles share one package-revision counter, so parallel runs could pick the same
# revision and the second promotion would fail with release-profile-conflict.
PROFILES = (V1, V2, V4)
SHORT = {V1: 'v1', V2: 'v2', V4: 'v4'}
# Must render exactly like the run-name in .github/workflows/dictionary.yml.
TITLE_SUFFIX = {V1: '', V2: ' v2', V4: ' v4'}
FAILING = ('blocked', 'failed', 'gave-up', 'no-runner', 'credential-required', 'channel-missing', 'channel-error')
RUN_BACKOFF = 6 * 3600
MAX_ATTEMPTS = 3
# The month's update starts on its second Saturday (UTC). Earlier months are never due, so
# an empty state file starts nothing by itself.
FIRST_PERIOD = '2027-01'
# Upstream often fixes a release within days: take the newest one that has settled.
SETTLED = 7 * DAY
RENEW_WITHIN = 10 * DAY
# A channel this close to its expiry is renewed before a new build is tried.
RENEW_FIRST = 3 * DAY
# GitHub gave a queued job no machine. Nothing ran, so the retry is sooner and unlimited.
NO_RUNNER_BACKOFF = 3 * 3600


def channel_url(profile):
    return f'repos/{REPO}/contents/channels/{profile}.json?ref=channel'


def run_title(profile, request_id):
    return 'Dictionary ' + request_id + TITLE_SUFFIX[profile]


def profile_state(state, profile):
    """v1 keeps the original top-level fields (format_version 1 unchanged); other
    profiles live under state['profiles'][id], which older watcher code ignores."""
    if profile == V1:
        return state
    return state.setdefault('profiles', {}).setdefault(profile, {})


def check_state(state):
    if state.get('format_version') != 1:
        raise ValueError('state-version')
    profiles = state.get('profiles', {})
    if not isinstance(profiles, dict) or set(profiles) - set(PROFILES[1:]) or \
            not all(isinstance(value, dict) for value in profiles.values()):
        raise ValueError('state-profiles')
    return state


class RequestError(Exception):
    def __init__(self, status=0):
        self.status = status
        super().__init__('github-request-failed')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RequestError(302)


class GitHub:
    def __init__(self, token=None, token_endpoint=None):
        self.token = token
        self.token_endpoint = token_endpoint

    def request(self, path, method='GET', body=None, etag=None):
        if not (path == self.token_endpoint or path.startswith((f'repos/{REPO}/', f'repos/{UPSTREAM}/'))):
            raise ValueError('api-scope')
        headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'rerime-release-watch/1',
                   'X-GitHub-Api-Version': '2026-03-10'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + (self.token() if callable(self.token) else self.token)
        if etag:
            headers['If-None-Match'] = etag
        if body is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request('https://api.github.com/' + path, method=method,
                                     headers=headers, data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError('response-size')
                return json.loads(raw) if raw else None, response.headers.get('ETag')
        except urllib.error.HTTPError as error:
            if error.code == 304:
                return None, etag
            raise RequestError(error.code) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise RequestError() from None



class AppCredential:
    """One short-lived token per busy process; no persistent token cache."""
    def __init__(self, config, key_path, clock=time.time):
        if set(config) != {'client_id', 'installation_id'}:
            raise ValueError('app-config')
        if not isinstance(config['client_id'], str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', config['client_id']):
            raise ValueError('app-client-id')
        if type(config['installation_id']) is not int or config['installation_id'] <= 0:
            raise ValueError('app-installation-id')
        if not key_path.is_file():
            raise ValueError('app-key-missing')
        self.config, self.key_path, self.clock = config, key_path, clock
        self.cached, self.expires = None, 0

    @staticmethod
    def encode(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')

    def jwt(self, now):
        header = self.encode(b'{"alg":"RS256","typ":"JWT"}')
        payload = self.encode(json.dumps(dict(iat=now-60, exp=now+540,
                                             iss=self.config['client_id'])).encode())
        message = (header + '.' + payload).encode('ascii')
        try:
            result = subprocess.run(['/usr/bin/openssl', 'dgst', '-sha256', '-sign',
                                     str(self.key_path)], input=message,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=10, check=True)
        except (OSError, subprocess.SubprocessError):
            raise ValueError('app-signing-failed') from None
        return message.decode() + '.' + self.encode(result.stdout)

    def __call__(self):
        now = int(self.clock())
        if self.cached and self.expires > now + 60:
            return self.cached
        endpoint = f'app/installations/{self.config["installation_id"]}/access_tokens'
        response, _ = GitHub(self.jwt(now), token_endpoint=endpoint).request(
            endpoint, method='POST', body={
                'repositories': [REPO.split('/')[1]],
                'permissions': {'actions': 'write', 'metadata': 'read'}})
        # Reject a broader or malformed response instead of silently accepting it.
        if not isinstance(response, dict) or response.get('permissions') != {'actions': 'write', 'metadata': 'read'}:
            raise ValueError('app-token-scope')
        repositories = response.get('repositories', [])
        if len(repositories) != 1 or repositories[0].get('full_name') != REPO:
            raise ValueError('app-token-repositories')
        token = response.get('token')
        if not isinstance(token, str) or not re.fullmatch(r'ghs_[A-Za-z0-9_.-]{1,4096}', token):
            raise ValueError('app-token-format')
        try:
            expiry = datetime.fromisoformat(response['expires_at'].replace('Z', '+00:00'))
            if expiry.tzinfo is None:
                raise ValueError('app-token-timezone')
            expires = int(expiry.timestamp())
        except (KeyError, TypeError, AttributeError, ValueError):
            raise ValueError('app-token-expiry') from None
        if not now + 60 < expires <= now + 3700:
            raise ValueError('app-token-lifetime')
        self.cached, self.expires = token, expires
        return token


def load_credential(directory):
    config = directory / 'github-app.json'
    key = directory / 'github-app.pem'
    if config.exists() or key.exists():
        return AppCredential(json.loads(config.read_text()), key)
    credential = directory / 'github-token'
    token = credential.read_text().strip() if credential.is_file() else None
    if token and not re.fullmatch(r'github_pat_[A-Za-z0-9_]+', token):
        raise ValueError('fine-grained-credential-required')
    return token


def release_identity(value):
    if value.get('draft') is not False or value.get('prerelease') is not False or not value.get('published_at'):
        raise ValueError('release-not-official')
    if type(value.get('id')) is not int or value['id'] <= 0:
        raise ValueError('release-id')
    return str(value['id'])


def period(now):
    """The month whose update is current: 'YYYY-MM', changing on each second Saturday."""
    today = datetime.fromtimestamp(now, timezone.utc).date()
    first = today.replace(day=1)
    second_saturday = first + timedelta(days=(5 - first.weekday()) % 7 + 7)
    if today < second_saturday:
        first = (first - timedelta(days=1)).replace(day=1)
    return first.strftime('%Y-%m')


def settled_release(releases, now):
    """The newest official release that is at least a week old."""
    ready = []
    for value in releases:
        if value.get('draft') is not False or value.get('prerelease') is not False or not value.get('published_at'):
            continue
        published = datetime.fromisoformat(value['published_at'].replace('Z', '+00:00')).timestamp()
        if published <= now - SETTLED:
            ready.append((published, release_identity(value)))
    if not ready:
        raise ValueError('no-settled-release')
    return max(ready)[1]


def channel_expiry(value):
    # Advisory scheduling only. Cloud producer verifies signature before any write.
    envelope = json.loads(base64.b64decode(value['content']))
    channel = json.loads(base64.b64decode(envelope['payload_base64'], validate=True))
    if channel.get('repository') != REPO or type(channel.get('expires_at')) is not int:
        raise ValueError('channel-shape')
    return channel['expires_at']


def save(path, state):
    temporary = path.with_suffix('.tmp')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        json.dump(state, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def lacked_runner(api, run):
    """True only when GitHub dropped a queued job because no hosted machine took it.
    Such a job is `cancelled` with no runner and no steps, while the run is `failure`.
    A person's cancellation ends the run as `cancelled`. A failed, timed-out or
    interrupted job has a runner. Both of those keep counting as real attempts."""
    if run['conclusion'] != 'failure':
        return False
    response, _ = api.request(f'repos/{REPO}/actions/runs/{run["id"]}/jobs?per_page=100')
    jobs = response['jobs']
    if any(job['conclusion'] not in ('success', 'skipped', 'cancelled') for job in jobs):
        return False
    dropped = [job for job in jobs if job['conclusion'] == 'cancelled']
    return bool(dropped) and not any(job.get('runner_id') or job.get('steps') for job in dropped)


def reconcile(api, slot, profile, now):
    pending = slot['pending']
    if pending.get('run_id'):
        run, _ = api.request(f'repos/{REPO}/actions/runs/{pending["run_id"]}')
    else:
        response, _ = api.request(WORKFLOW + '/runs?event=workflow_dispatch&branch=main&per_page=100')
        title = run_title(profile, pending['request_id'])
        matches = [run for run in response['workflow_runs'] if run.get('display_title') == title]
        if not matches:
            if now - pending['created_at'] > DAY:
                slot['blocked'] = 'dispatch-not-found'
            return 'awaiting-run'
        if len(matches) != 1:
            slot['blocked'] = 'duplicate-correlation'
            return 'blocked'
        run = matches[0]
        pending['run_id'] = run['id']
    if run['status'] != 'completed':
        return 'running'
    no_runner = lacked_runner(api, run)  # Before any change: a request error retries next tick.
    slot['last_run_id'] = run['id']
    slot['last_conclusion'] = run['conclusion']
    slot.pop('pending')
    if no_runner:
        slot.setdefault('no_runner_since', now)
        slot['attempts'] = max(0, slot.get('attempts', 0) - 1)  # Undo this dispatch's count.
        slot['retry_after'] = now + NO_RUNNER_BACKOFF
        return 'no-runner'
    slot.pop('no_runner_since', None)
    if run['conclusion'] == 'success':
        if pending['operation'] == 'release':
            slot['completed_release'] = pending['release_id']
            slot['completed_period'] = pending.get('period')
        slot['attempts'] = 0
        slot['next_channel_check'] = 0
        return 'completed'
    slot['retry_after'] = now + RUN_BACKOFF
    if slot.get('attempts', 0) >= MAX_ATTEMPTS:
        if pending['operation'] == 'release':
            # Wait for next month or a manual release. Renewals must go on.
            slot['gave_up_period'] = pending.get('period')
            slot['attempts'] = 0
        else:
            slot['blocked'] = 'workflow-failed'
    return 'failed'


def monthly_release(api, state, now):
    """Chosen once a month, so every profile is built from the same upstream release."""
    chosen = state.get('monthly_release', {})
    if chosen.get('period') != period(now):
        releases, _ = api.request(f'repos/{UPSTREAM}/releases?per_page=20')
        chosen = state['monthly_release'] = dict(period=period(now), release_id=settled_release(releases, now))
    return chosen['release_id']


def check_channel(api, slot, profile, now, persist):
    """Returns None when the channel expiry is known, else a typed per-profile event.
    A missing channel is never bootstrapped by the watcher; the profile is skipped
    and rechecked daily while other profiles continue."""
    if now >= slot.get('next_channel_check', 0):
        try:
            channel, _ = api.request(channel_url(profile))
            slot['expires_at'] = channel_expiry(channel)
            slot.pop('channel_missing', None)
        except RequestError as error:
            if error.status != 404:
                return 'channel-error'  # Retried next tick; other profiles unaffected.
            slot.pop('expires_at', None)
            slot['channel_missing'] = True
        except (ValueError, KeyError, TypeError):
            return 'channel-error'
        slot['next_channel_check'] = now + DAY
        persist()
    return 'channel-missing' if slot.get('channel_missing') else None


def wanted_operation(slot, now):
    remaining = slot['expires_at'] - now
    if remaining <= RENEW_FIRST:
        return 'renew'
    current = period(now)
    if current >= FIRST_PERIOD and current not in (slot.get('completed_period'), slot.get('gave_up_period')):
        return 'release'
    return 'renew' if remaining <= RENEW_WITHIN else None


def dispatch(api, state, slot, profile, operation, now, persist):
    release_id = monthly_release(api, state, now) if operation == 'release' else ''
    pending = dict(operation=operation, release_id=release_id, period=period(now),
                   request_id=uuid.uuid4().hex, created_at=now)
    slot['pending'] = pending
    series = f'{operation} {period(now)}'  # Failures of an earlier month or operation do not count.
    slot['attempts'] = (slot.get('attempts', 0) if slot.get('attempts_for') == series else 0) + 1
    slot['attempts_for'] = series
    persist()  # A crash or ambiguous POST must reconcile; never blindly resend.
    inputs = {key: pending[key] for key in ('operation', 'release_id', 'request_id')}
    if profile != V1:
        inputs['profile'] = profile  # v1 omits it; the workflow default is v1.
    try:
        api.request(WORKFLOW + '/dispatches', method='POST', body=dict(ref='main', inputs=inputs))
    except RequestError as error:
        if error.status in (400, 401, 403, 404, 422):
            slot.pop('pending')
            slot['blocked'] = 'dispatch-access-or-input'
            persist()
        raise
    return 'dispatched'


def tick(api, state, now, persist):
    """Returns {short profile name: event}. Blocked, backoff and channel state are
    per profile; at most one profile has an unresolved dispatch at a time."""
    slots = {profile: profile_state(state, profile) for profile in PROFILES}
    results = {SHORT[profile]: 'blocked' for profile in PROFILES if slots[profile].get('blocked')}
    active = [profile for profile in PROFILES if SHORT[profile] not in results and slots[profile].get('pending')]
    if active:
        for profile in PROFILES:
            if profile in active:
                results[SHORT[profile]] = reconcile(api, slots[profile], profile, now)
                persist()
            else:
                results.setdefault(SHORT[profile], 'waiting')
        return results
    if len(results) == len(PROFILES):
        return results
    wanted = []
    for profile in PROFILES:
        slot = slots[profile]
        if SHORT[profile] in results:
            continue
        event = check_channel(api, slot, profile, now, persist)
        if event is None and now < slot.get('retry_after', 0):
            # A shortage that lasts a day stays visible between retries.
            event = 'no-runner' if now - slot.get('no_runner_since', now) >= DAY else 'backoff'
        if event is None:
            operation = wanted_operation(slot, now)
            if operation:
                wanted.append((profile, operation))
                event = 'waiting'
            else:
                event = 'gave-up' if slot.get('gave_up_period') == period(now) else 'unchanged'
        results[SHORT[profile]] = event
    if wanted:
        profile, operation = wanted[0]
        if not api.token:
            results[SHORT[profile]] = 'credential-required'
        else:
            results[SHORT[profile]] = dispatch(api, state, slots[profile], profile, operation, now, persist)
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--probe', action='store_true')
    args = parser.parse_args()
    if args.probe:
        api = GitHub()
        releases, _ = api.request(f'repos/{UPSTREAM}/releases?per_page=20')
        days = {}
        for profile in PROFILES:
            try:
                channel, _ = api.request(channel_url(profile))
                days[SHORT[profile]] = (channel_expiry(channel) - int(time.time())) // DAY
            except RequestError as error:
                if error.status != 404:
                    raise
                days[SHORT[profile]] = None  # Channel file missing for this profile.
        print(json.dumps(dict(event='probe-ok', release_id=settled_release(releases, int(time.time())),
                              channel_days_remaining=days)))
        return
    args.state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(args.state.with_suffix('.lock'), 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('{"event":"already-running"}')
            return
        state = check_state(json.loads(args.state.read_text()) if args.state.exists() else {'format_version': 1})
        token = load_credential(Path(os.environ.get('CREDENTIALS_DIRECTORY', '/nonexistent')))
        results = tick(GitHub(token), state, int(time.time()), lambda: save(args.state, state))
        print(json.dumps(dict(event='tick', profiles=results,
                              run_ids={SHORT[p]: profile_state(state, p).get('last_run_id') for p in PROFILES})))
        if any(result in FAILING for result in results.values()):
            raise SystemExit(1)


if __name__ == '__main__':
    try:
        main()
    except RequestError as error:
        print(json.dumps(dict(event='github-error', status=error.status)))
        raise SystemExit(1) from None
    except (ValueError, KeyError, OSError):
        print('{"event":"invalid-state-or-configuration"}')
        raise SystemExit(1) from None
