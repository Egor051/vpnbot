# Making a release

What to do when asked to "make a new release". Only the release PR is made by hand. Once it is merged,
the [`Release`](../.github/workflows/release.yml) workflow creates the tag `vX.Y.Z`, publishes the release
text and attaches `install.sh` and `SHA256SUMS`.

🇷🇺 Russian version: [releasing.ru.md](releasing.ru.md)

**Never create the tag by hand.** Relays update to the newest tag and `install.sh` installs the latest
release: a bad tag is what the servers install from that moment on. The workflow creates the tag as its
last step, on a commit with green CI and together with a finished release.

## Steps

### 1. Pick the number

```bash
git fetch origin main --tags
```

```bash
git log --first-parent --oneline "$(git tag -l 'v*' --sort=-v:refname | head -n 1)"..origin/main
```

Read these changes and the `[Unreleased]` section of `CHANGELOG.md`, pick the number by
[SemVer](https://semver.org/) and say why in the PR description:

| What changed | Number |
|---|---|
| Something breaks: the owner has to act, or it does not work after the update | MAJOR |
| There are new features (an `Added` section) | MINOR |
| Only fixes | PATCH |

### 2. The branch `release/vX.Y.Z`

From a fresh `origin/main`, one commit `Release X.Y.Z`:

- `pyproject.toml`: `version = "X.Y.Z"`;
- `CHANGELOG.md`: what is under `[Unreleased]` moves to
  `## [X.Y.Z](https://github.com/Egor051/vpnbot/releases/tag/vX.Y.Z) — YYYY-MM-DD`, an empty
  `## [Unreleased]` stays above it, and the link at the end of the file becomes
  `[Unreleased]: https://github.com/Egor051/vpnbot/compare/vX.Y.Z...HEAD`;
- `docs/releases/vX.Y.Z.md`: the release text, [template below](#the-release-text).

Check it before the push, no network needed. The command names what is missing, or prints the finished
release text:

```bash
python3 scripts/release.py check
```

### 3. The PR

Titled `Release X.Y.Z`. Wait for green CI and merge it with an ordinary merge commit. If another PR with an
`[Unreleased]` entry got into `main` meanwhile, update the branch first and move the entry to the version's
section: `[Unreleased]` must be empty in the release commit.

**Until step 4 is over, merge no PR that changes `.github/workflows/`** (Dependabot's included). GitHub does
not let `GITHUB_TOKEN` put a tag on a commit whose workflow files differ from those of the current `main`.
Other PRs may be merged: the release is made of the commit CI tested, not of `main` as it is now.

### 4. Check the release

Wait for CI on `main` (about a minute when the merge has the tree the PR's CI passed on, a full run
otherwise), then for the `Release` run on the
[workflow's page](https://github.com/Egor051/vpnbot/actions/workflows/release.yml). Make sure the tag is on the
merge commit of the release PR, the release is marked latest and has two files:

```bash
gh api repos/Egor051/vpnbot/releases/latest --jq '.html_url, .tag_name, .assets[].name'
```

```bash
gh api repos/Egor051/vpnbot/commits/vX.Y.Z --jq .sha
```

Give the owner the link to the release.

## The release text

`docs/releases/vX.Y.Z.md`, in Russian, for the owner of a server: what they will see and what they have to do,
not a retelling of the commits. Drop the sections you do not need. The workflow adds the install command and
the link to the full list of changes itself. Past texts are on the
[releases page](https://github.com/Egor051/vpnbot/releases).

```markdown
## X.Y.Z — ГГГГ-ММ-ДД

<!-- Какой это релиз и что в нём главное. Есть ли breaking changes, меняется ли схема БД. -->

> **При обновлении:**
> * <!-- Что сделать или знать до обновления. Нечего сказать — уберите блок. -->

### Добавлено

* **<!-- Что появилось -->**: <!-- где это в боте и что даёт -->

### Безопасность

* **<!-- Что закрыто -->**: <!-- чем это грозило -->

### Изменено

* **<!-- Что работает иначе -->**: <!-- как теперь -->

### Исправлено

* **<!-- Что было не так -->**: <!-- как теперь -->
```

`tests/test_release.py` checks the file of the current version: it exists, the heading and the date match
`CHANGELOG.md`, no section is empty and nothing is left unfilled, the size is within GitHub's limit.

## When a release goes out

`Release` runs after every CI on `main`. When the version in `pyproject.toml` already has a tag, it is an
ordinary merge: nothing to release. When the version is new, all of this must hold:

- CI is green on this very commit;
- the version is `MAJOR.MINOR.PATCH` and newer than every existing tag;
- the version's section in `CHANGELOG.md` is dated, `[Unreleased]` is empty, the release text is in order;
- the version does not belong to an earlier commit. A commit merged right after the release one carries the
  same version, but a release of it would take in somebody else's PR. The version belongs to the first commit
  that can be released: its files are in order, its CI is green or still running.

Otherwise the run fails and names the reason, publishing nothing. Then: a draft release on that commit (no tag
yet, servers do not see it), the files, a check by downloading them back, the publication, which creates the
tag, and a check of what was published.

## When something failed

Before the publication there is no tag, and the servers have noticed nothing.

| What happened | What to do |
|---|---|
| CI is red on the release commit | A flake: re-run CI. A real bug: fix it in the next PR; the version moves to that commit, and the fix goes straight to the version's section of the changelog |
| `Release` named a reason in the files (`[Unreleased]` not empty, no text) | Fix it in the next PR, the version moves to that commit |
| GitHub failed during the upload or the publication | `Re-run failed jobs` in the failed run. It goes on with the same draft and makes no second one |
| The run is gone, or another commit is needed | Actions → `Release` → `Run workflow`: the `sha` of the release commit, `dry_run` off. With `dry_run` on, the run only shows what would go out |
| 403 or 404, and files of `.github/workflows/` are named | A workflow changed in `main` after the release commit. Release the next number with a new release PR: rename the version that never went out in `CHANGELOG.md` and `docs/releases/` |
| 422 that mentions rules (`rule`, `restricted`) | A repository rule forbids creating `v*` tags: the owner allows it in Settings → Rules |
| Several drafts, or extra files in the draft | Delete what is extra on the releases page and repeat |
| The release is out, but the check after the publication is red | The workflow does not change what is published. See what did not match; if the release is bad, release the next PATCH |

If you may not start a run (403), ask the owner: the link to the failed run and which button to press.

[`release-installer.yml`](../.github/workflows/release-installer.yml) is the spare way: it attaches the same
files to a tag that was made by hand after all, or once more to a release that is out. The automatic release
does not depend on it.

## Repository settings

The owner checks them, once:

- Settings → Actions → General: Actions are allowed, `actions/checkout` among them. `Workflow permissions` may
  stay `Read`: the workflow asks for the write right itself, for one job;
- Settings → Rules → Rulesets: no rule for `v*` tags that forbids creating them.
