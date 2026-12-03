# flutter-play-release

A Claude Code skill that takes a tested Flutter app to Google Play. In any Flutter
project, tell Claude:

> The app is working fine on my phone after testing. Now prepare the app for release.

Claude inspects the project, asks for what it can't work out in one batch
(package name, contact email, client's service-account JSON, push or not), then
handles everything else. It stops again only for steps that need the Play Console
(creating the app, the first manual upload, the App content forms). The playbook
is in `SKILL.md`.

When it's done, you can run the app's releases **from the Claude phone app**,
with the laptop off. Open a Claude Code cloud session on the repo and say
"release 1.0.1 to closed testing", "what's on Play?" or "promote to production".
GitHub Actions does the work with keys kept in GitHub secrets, and the session
reads the result back.

## How to use it

### 1. Install (once per computer)

```sh
git clone https://github.com/huzaifak08/flutter-play-release.git ~/.claude/skills/flutter-play-release
pip install pillow google-api-python-client google-auth requests pynacl
```

You also need Flutter, a JDK 17 (for `keytool` and `jarsigner`) and Git on your PATH.

### 2. Set up the report email (once)

Copy `templates/gmail.env.example` to `~/.play-release/gmail.env` and fill it in:

```
GMAIL_SENDER=you@gmail.com
GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
REPORT_RECIPIENT=you@gmail.com
```

The app password comes from https://myaccount.google.com/apppasswords (it needs
2-Step Verification). If you skip this, Claude asks for it the first time it
sends a report.

### 3. Release an app

1. Test the app on your phone.
2. Open the project in Claude Code and say:

   > The app is working fine on my phone after testing. Now prepare the app for release.

   Or type `/flutter-play-release`.
3. Answer one batch of questions:
   - **New app or update?** For an update, have the client's existing keystore,
     alias, passwords and highest versionCode ready.
   - **Package name**, e.g. `com.clientname.app`. It can't be changed after the
     first upload.
   - **Public contact email** for the store listing and privacy policy.
   - **Service account JSON** from the client's Play account. Claude lists the
     ones it finds in Downloads, or says "not created yet" and walks you through it.
   - **GitHub**: push to `main`, push to a branch, or don't push. For automatic
     secrets, also provide a GitHub token with "Secrets: Read and write" on the
     repo.
   - **Report recipient**: you, or you and the client.
4. Claude works through the rest by itself. It stops only for steps that must
   happen in the client's Play Console:
   - create the app with the exact package name
   - upload the first `.aab` by hand to Internal testing and roll it out
     (Google's API can't upload an app's very first build)
   - invite the service account under Users and permissions
   - fill in the App content forms from `store/android/play-console-answers.md`
   - upload the foldable screenshots from `store/android/foldable/` (the API
     has no slot for them)

   After each one, Claude asks "Done?", checks access again and carries on.
5. Claude checks that CI can reach Play, then asks you to:
   - install the **Claude GitHub App** on the repo
   - open the repo in the Claude app → **Code**, so you can run releases from your phone
6. When it finishes you get the report email with the icon, feature graphic and
   screenshots, and a short summary of anything left to do.

### 4. Ship updates afterwards (phone or laptop)

**From your phone:** Claude app → **Code** → session on the repo. Say what you
want in plain words:

- "Fix X and release 1.0.1 to closed testing"
- "What's on Play right now?"
- "Promote closed testing to production"
- "Update the store screenshots / description"
- "Run the tests"

The session follows the repo's `CLAUDE.md`:
1. It sends a command to GitHub Actions in a commit message, such as
   `[play: release 1.0.1 alpha]`.
2. It waits for the result on the `ci-status` branch.
3. It tells you how it went, with the download link for the `.aab`.

It asks before anything goes to open testing or production.

**From the laptop:** the same commands work as commit messages, or as tags:

```sh
git tag v1.0.1          # internal testing
git tag v1.0.1-alpha    # closed testing
git push origin --tags
```

Every release runs the tests, builds a signed bundle and saves it on the repo's
**Releases** page. It also uploads it to Play and emails the report. The
versionCode is set by CI, so bump nothing by hand.

### If a run gets interrupted

Just ask Claude to continue the release. It reads `.release/progress.md` in the
project and picks up from the first unfinished step.

### For each client

- **Connect Google Drive to Claude** (claude.ai → Settings → Connectors). Then
  every new keystore is uploaded automatically to a **Key Stores** folder in your
  Drive, named `<app_name>_<keyAlias>_<storeFile>_<keyPassword>`, e.g.
  `Tippora_upload_upload-keystore.jks_<password>`. The folder is created if it
  doesn't exist. Without Drive, Claude reminds you to save the key yourself.
- Also keep `~/play-release-vault/` backed up (cloud drive, external disk). It
  holds every client's upload key and passwords.
- Each client's Play account needs its own service account JSON. Name the files
  so you can tell them apart, e.g. `clientname-play.json`.
- Never let Claude generate a new keystore for an app that's already on Play.
  Choose "update" and supply the existing one.

## What gets created in the project

| Path | What |
|---|---|
| `android/app/upload-keystore.jks`, `android/key.properties` | upload key (git-ignored) |
| `android/app/build.gradle.kts` | release signing (local file or CI env vars), R8 |
| `.github/workflows/android-release.yml` | commands (commit message or tag) → test, signed AAB, Play, GitHub Release, email; status, listing, promote |
| `tool/release/` | `ci.py`, `play_api.py`, `send_release_email.py`, used by CI and by cloud sessions |
| `tool/cloud/setup.sh` | installs Flutter in a Claude cloud environment |
| `CLAUDE.md` | "Google Play releases" section: tells cloud sessions how to release |
| `ci-status` branch (on GitHub) | `STATUS.md` / `HISTORY.md`: the result of every CI command |
| `docs/RELEASING.md`, `docs/privacy-policy.md` | release docs, public privacy policy |
| `tool/store/screenshots_test.dart` | renders the real UI to screenshots |
| `store/android/` | listing.json, store_config.json, icon, feature graphic, phone and foldable screenshots, Play Console answers |
| `.release/progress.md` | resume point if a session is interrupted (git-ignored) |

## Outside the project

| Path | What |
|---|---|
| Google Drive → `Key Stores/` | every new keystore, named `<app_name>_<keyAlias>_<storeFile>_<keyPassword>` (when Drive is connected) |
| `~/play-release-vault/<package>/` | **backup of every client's keystore and passwords. Back this folder up.** |
| `~/.play-release/gmail.env` | your Gmail address and app password for the release report email |

## Scripts (`scripts/`)

| Script | Purpose |
|---|---|
| `rename_package.py` | change the app ID on Android, iOS, macOS and Linux (`--dry-run` first) |
| `setup_signing.py` | keystore, key.properties, Gradle signing, vault backup |
| `keystore_drive_info.py` | Drive file name and upload reference for the Google Drive keystore backup |
| `install_ci.py` | workflow, `tool/release/`, cloud setup, CLAUDE.md section, RELEASING.md (`--version-offset` for apps already on Play) |
| `ci.py` | CI helper: reads the command, writes the `ci-status` branch (copied into each repo) |
| `compose_store_assets.py` | icon, feature graphic, captioned and foldable screenshots, checked against Play's rules |
| `play_api.py check/status/upload/promote` | check access (with exact fixes), show tracks, upload the listing, promote between tracks |
| `set_github_secrets.py` | set the CI secrets with a GitHub token (5 required + Gmail ones if configured) |
| `find_service_accounts.py` | find downloaded service-account keys |
| `send_release_email.py` | email the release report with all store assets attached |
