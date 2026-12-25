# Working on this repository

Rules for people and agents who change the dictionary build. What it does: [README.md](README.md).

## Always apply

- This repository is public. Commit no host address, account, credential, local path, user
  dictionary or typing data, and put none into workflow inputs or logs.
- **Publishing needs the maintainer's word.** `scripts/local-release.py` without `--publish` only
  checks and builds. Never read or print the signing key.
- A published release is never overwritten or deleted by hand, and the channel branch never
  moves backward. Older content returns as a new, higher revision.
- One publisher at a time: a local release and a workflow run take the same next revision.

## Goes with

- **Upstream stays byte-identical.** `recipe/` and `locks/recipe.json` are locked. Fix an upstream
  rule or entry in an overlay (`tools/recipe_corrections.json` and its neighbours), never in the
  recipe.
- **The App trusts exact identities.** A change to `contract/`, a profile, a key or the engine lock
  needs client support first; see [release recovery](docs/release-recovery.md).
- **Every correction** has a test in `tests/` and a paragraph in its document.

## Read when

| Task | Read |
| --- | --- |
| Correcting a spelling rule or an entry | [docs/recipe-corrections.md](docs/recipe-corrections.md) |
| Building, publishing, renewing, recovering | [docs/release-recovery.md](docs/release-recovery.md) |
| Mirrors and how long releases are kept | [docs/mirrors.md](docs/mirrors.md) |
| 小鹤双拼 or Emoji additions | [docs/xiaohe-shuangpin.md](docs/xiaohe-shuangpin.md), [docs/regional-emoji-additions.md](docs/regional-emoji-additions.md) |

## Check

`python3 -m unittest discover -s tests -v`, then
`python3 scripts/local-release.py` for a change that affects a package.
