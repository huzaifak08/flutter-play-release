# Releasing {{APP_NAME}} to Google Play

Package name: `{{PACKAGE}}`

Everything Google Play goes through
[.github/workflows/android-release.yml](../.github/workflows/android-release.yml):
releases, status checks, listing uploads and track promotions. It runs on
GitHub's servers, so you can drive it from the laptop, from github.com, or from
a Claude Code cloud session in the Claude phone app.

## Commands

Send a command in a **commit message**, pushed to any branch (an empty commit is
fine), or as a **tag**:

| Goal | Commit message contains | Or tag |
| --- | --- | --- |
| Run analyze and tests | `[play: test]` | `play-test-<anything>` |
| Build, sign, upload a release | `[play: release 1.2.3 alpha]` | `v1.2.3` (internal), `v1.2.3-alpha` |
| Show what's on Play | `[play: status]` | `play-status-<anything>` |
| Upload listing text and graphics | `[play: listing]` | `play-listing-<anything>` |
| Move the newest release to another track | `[play: promote alpha production]` | `play-promote-alpha-production-<anything>` |

```sh
git commit --allow-empty -m "Release 1.2.3 [play: release 1.2.3 alpha]"
git push
# or
git tag v1.2.3 && git push origin v1.2.3
```

You can also run it by hand: Actions → **Android Release** → Run workflow.

- **Tracks:** `internal` (internal testing), `alpha` (closed testing), `beta`
  (open testing), `production`. Add `draft` (`[play: release 1.2.3 internal draft]`
  or tag `v1.2.3-internal-draft`) only while Play says the app is still a draft.
- **Version name** comes from the command (blank = `pubspec.yaml`).
- **Version code** is `run number + {{VERSION_OFFSET}}`, so it always goes up. If you
  ever upload a build by hand with a higher code, raise `VERSION_OFFSET` in the workflow.
- **A release** runs analyze and tests, builds a signed, obfuscated AAB, and
  saves it on the repo's **Releases** page as `<App>_<version>+<code>.aab`. Then
  it uploads it to Play and emails the report, if the Gmail secrets are set.
  The AAB, R8 mapping and Dart debug symbols are also kept as a workflow artifact
  for 30 days. You need the symbols to read obfuscated stack traces (`flutter symbolize`).
- **A release from a branch other than main** fast-forwards `main` to it when it
  can. Otherwise the status says to merge.
- Ordinary pushes without a command skip every job.

## Results: the `ci-status` branch

Every command writes `STATUS.md` (latest run) and `HISTORY.md` (recent runs)
to the `ci-status` branch. This includes the tests, build, Play upload,
GitHub Release link, email, and Play's tracks after the run. Read it on
github.com, or with git:

```sh
git fetch origin ci-status && git show FETCH_HEAD:STATUS.md
```

## Releasing from your phone (Claude cloud session)

One-time setup:

1. Install the **Claude GitHub App** on this repo:
   https://github.com/apps/claude/installations/new → **Only select repositories**
   → this repo → Install.
2. In the Claude app → **Code**, connect GitHub and pick this repo. When it asks
   for an environment, the defaults are fine. To let sessions run tests faster,
   add `bash tool/cloud/setup.sh` as the environment's setup script.
3. Start a session on the repo and say, for example, *"What's on Play right now?"*
   or *"Fix the typo on the settings screen and release 1.0.3 to closed testing."*

The session reads `CLAUDE.md`, sends the command, waits for `ci-status`, and
reports back. The upload keystore and the Play key never leave GitHub secrets.

## One-time setup (done by the release skill)

### 1. Upload keystore

```sh
keytool -genkey -v -keystore android/app/upload-keystore.jks \
  -keyalg RSA -keysize 2048 -validity 10000 -alias upload
```

Keep this file and its passwords somewhere safe. `*.jks` and `key.properties`
are git-ignored, so never commit them. With Play App Signing (the default),
Google holds the app signing key. A lost upload key can be reset through Play
Console support.

### 2. Create the app in Play Console

1. Create the app in [Play Console](https://play.google.com/console).
2. Upload the first `build/app/outputs/bundle/release/app-release.aab` **by hand**
   to Internal testing and roll it out. The Play API can't upload an app's very first build.
3. Fill in the store listing, content rating, data safety form, privacy policy
   and target audience.

### 3. Service account for the Play API

1. In Google Cloud Console, create a project and enable the **Google Play
   Android Developer API**.
2. Create a service account and download a JSON key for it.
3. In Play Console → **Users and permissions**, invite the service account's
   email. Give it this app, release permissions (testing tracks, and production
   if CI should release there) and Edit store listing.

### 4. GitHub secrets

Repo → Settings → Secrets and variables → Actions:

| Secret | Value |
| --- | --- |
| `ANDROID_KEYSTORE_BASE64` | PowerShell: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("android\app\upload-keystore.jks"))` |
| `ANDROID_KEYSTORE_PASSWORD` | keystore password |
| `ANDROID_KEY_ALIAS` | `upload` |
| `ANDROID_KEY_PASSWORD` | key password |
| `PLAY_SERVICE_ACCOUNT_JSON` | full contents of the service account JSON |
| `GMAIL_SENDER`, `GMAIL_APP_PASSWORD`, `REPORT_RECIPIENT` | optional: release report email |

Without `PLAY_SERVICE_ACCOUNT_JSON`, a release still builds and lands on the
Releases page, but isn't uploaded to Play.
