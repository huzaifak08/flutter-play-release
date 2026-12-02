# Releasing {{APP_NAME}} to Google Play

Package name: `{{PACKAGE}}`

Releases are built and uploaded by
[.github/workflows/android-release.yml](../.github/workflows/android-release.yml).

## One-time setup

### 1. Create the upload keystore

```sh
keytool -genkey -v -keystore android/app/upload-keystore.jks \
  -keyalg RSA -keysize 2048 -validity 10000 -alias upload
```

Keep this file and its passwords somewhere safe (e.g. a password manager).
`*.jks` and `key.properties` are git-ignored, so never commit them.
If you use Play App Signing (the default), Google holds the app signing key
and a lost upload key can be reset through Play Console support.

For local release builds, copy `android/key.properties.example` to
`android/key.properties` and fill in the passwords.

### 2. Create the app in Play Console

1. Create the app in [Play Console](https://play.google.com/console).
2. Build a bundle locally: `flutter build appbundle --release`.
3. Upload `build/app/outputs/bundle/release/app-release.aab` **by hand** to
   the Internal testing track. The Play API can't upload the very first build
   of an app, so this first upload has to be manual.
4. Fill in the store listing, content rating, data safety form, privacy policy
   and target audience. Play needs all of these before anything can be published.

### 3. Create a service account for CI

1. In Google Cloud Console, create a project (or use an existing one) and
   enable the **Google Play Android Developer API**.
2. Create a service account and download a JSON key for it.
3. In Play Console → **Users and permissions**, invite the service account's
   email and give it release permissions for {{APP_NAME}}.

### 4. Add GitHub secrets

Go to GitHub repo → Settings → Secrets and variables → Actions:

| Secret | Value |
| --- | --- |
| `ANDROID_KEYSTORE_BASE64` | `base64 -w 0 android/app/upload-keystore.jks` (PowerShell: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("android\app\upload-keystore.jks"))`) |
| `ANDROID_KEYSTORE_PASSWORD` | keystore password |
| `ANDROID_KEY_ALIAS` | `upload` |
| `ANDROID_KEY_PASSWORD` | key password |
| `PLAY_SERVICE_ACCOUNT_JSON` | full contents of the service account JSON |

If Play rejects an upload because the app is still a draft (no release has
been rolled out yet), run the workflow by hand from the Actions tab and pick
status **draft**. Once your first manual internal release is rolled out,
tag pushes work with the default **completed** status.

## Shipping a release

```sh
git tag v1.0.1
git push origin v1.0.1
```

This runs analyze and tests, builds a signed, obfuscated AAB, and uploads it to the
**internal** track. To pick another track (alpha/beta/production), run the
workflow by hand from the Actions tab.

- **Version name** comes from the tag (`v1.0.1` → `1.0.1`).
- **Version code** is `GitHub run number + {{VERSION_OFFSET}}`, so it always goes up. If you
  ever upload a build by hand with a higher code, raise the offset in the workflow.
- The AAB, R8 mapping and Dart debug symbols are kept as workflow artifacts
  for 30 days. You need the symbols to read obfuscated stack traces
  (`flutter symbolize`).
