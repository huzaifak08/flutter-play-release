# flutter-play-release

A Claude Code skill that takes a tested Flutter app to Google Play. In any Flutter
project, tell Claude:

> The app is working fine on my phone after testing. Now prepare the app for release.

Claude inspects the project, asks for what it can't work out in one batch
(package name, contact email, client's service-account JSON, push or not), then
handles everything else. It stops again only for steps that need the Play Console
(creating the app, the first manual upload, the App content forms). The playbook
is in `SKILL.md`.

## What gets created in the project

| Path | What |
|---|---|
| `android/app/upload-keystore.jks`, `android/key.properties` | upload key (git-ignored) |
| `android/app/build.gradle.kts` | release signing (local file or CI env vars), R8 |
| `.github/workflows/android-release.yml` | tag `vX.Y.Z` → test → signed AAB → Play |
| `docs/RELEASING.md`, `docs/privacy-policy.md` | release docs, public privacy policy |
| `tool/store/screenshots_test.dart` | renders the real UI to screenshots |
| `store/android/` | listing.json, store_config.json, icon, feature graphic, phone and foldable screenshots, Play Console answers |
| `.release/progress.md` | resume point if a session is interrupted (git-ignored) |

## Outside the project

| Path | What |
|---|---|
| `~/play-release-vault/<package>/` | **backup of every client's keystore and passwords. Back this folder up.** |
| `~/.play-release/gmail.env` | your Gmail address and app password for the release report email |

## Scripts (`scripts/`)

| Script | Purpose |
|---|---|
| `rename_package.py` | change the app ID on Android, iOS, macOS and Linux (`--dry-run` first) |
| `setup_signing.py` | keystore, key.properties, Gradle signing, vault backup |
| `install_ci.py` | GitHub Actions workflow + RELEASING.md (`--version-offset` for apps already on Play) |
| `compose_store_assets.py` | icon, feature graphic, captioned and foldable screenshots, checked against Play's rules |
| `play_api.py check/upload` | check service-account access (with exact fixes) and upload the listing |
| `set_github_secrets.py` | set the 5 CI secrets with a GitHub token |
| `find_service_accounts.py` | find downloaded service-account keys |
| `send_release_email.py` | email the release report with all store assets attached |
