---
name: flutter-play-release
description: Take a tested Flutter app all the way to Google Play, then hand it over to Claude cloud sessions so the developer can test, release, promote and update the listing from the Claude phone app without a laptop. Covers package rename, upload keystore and signing (backed up to Google Drive → Key Stores when connected), release build, GitHub Actions CI/CD driven by commit-message or tag commands (release, status, listing, promote, test) with results on a ci-status branch, store listing text, icon, feature graphic, phone and foldable screenshots, privacy policy, Play Console form answers, GitHub secrets, Play API listing upload, Claude GitHub App and cloud environment setup, commit and push, and an emailed release report. Use when the user says the app works and asks to "prepare the app for release", "get it ready for the Play Store", "publish to Play", or similar, including for client apps on the client's Play account.
---

# Flutter → Google Play release, end to end

The user is a developer who ships apps for many clients, each on the client's own
Play account. They've already tested the app on a phone. Your job is to take it
from "works on my phone" to "CI publishes it to Play", doing everything you can
yourself. **Stop only for things only the user can provide or do**, then carry on
until the end.

After this run, the developer often works **only from the Claude phone app**,
in Claude Code cloud sessions with no laptop. So the finished repo must let a
cloud session test, release, promote and update the listing on its own. The
signing key and Play key stay in GitHub secrets, and every Play action runs in
GitHub Actions (Phases 5 and 10).

`$SKILL` below means this skill's folder: `~/.claude/skills/flutter-play-release`.
Scripts are standard Python. Run them with the Python used for the user's other
projects (on Windows try `"$LOCALAPPDATA/Programs/Python/Python313/python.exe"`,
then `python`). Use `-I` when running a script from inside a downloaded folder.

## Ground rules

- **Track progress** in `.release/progress.md` in the project (add `.release/` to
  `.gitignore`). Tick each phase as you finish it. If a session is interrupted,
  read this file first and resume from the first unticked phase.
- **Ask in batches.** Use AskUserQuestion with 2–4 questions at once. Offer the
  options you worked out (detected package name, emails, key files). The user can
  always type their own answer.
- **Never print secrets**: keystore passwords, app passwords, private keys or tokens.
  They live only in git-ignored files, the vault, and the Google Drive backup file
  name (Phase 3b, by the user's choice).
- **Never generate a new keystore for an app that's already on Play.** An update must
  be signed with the existing upload key. Ask the user for it.
- **Check every claim against the code** before it goes in the listing, privacy
  policy or Data safety answers. These are legal statements made in the client's name.
- Pushing to GitHub, setting secrets and uploading to Play are outward-facing.
  Do them only after the user agrees in Phase 1. That one answer covers the whole run.
- Look at every generated image with the Read tool before shipping it.

## Phase 0 — Inspect (no questions yet)

Find out yourself:
1. `flutter --version`; `git status` (it should be clean, or commit or stash with the user's OK);
   `git remote get-url origin`. Is the repo public or private? An unauthenticated
   `curl -s -o /dev/null -w "%{http_code}" https://api.github.com/repos/<owner>/<repo>`
   returns 200 only for public repos.
2. App name (`android:label`), current `applicationId`, `version:` in pubspec,
   Gradle DSL (`.kts` or Groovy), whether signing is already set up
   (`android/key.properties`, `*.jks`).
3. What the app does: read `lib/` (screens, main flows) so you can write the listing
   and pick screenshot scenes.
4. **Data-collection audit**, for the privacy policy and Data safety form:
   - The merged release manifest's permissions. Build once with
     `flutter build appbundle --release`, then grep `uses-permission` in
     `build/app/intermediates/merged_manifest/release/**/AndroidManifest.xml`.
     Entries like `<package>.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION` are internal
     and harmless.
   - pubspec dependencies that collect or send data: firebase_* (analytics,
     crashlytics, auth, firestore, messaging), google_mobile_ads, sentry,
     onesignal, http, dio, supabase, location/geolocator, camera, image_picker,
     contacts, in_app_purchase, google_sign_in and similar.
   - Whether anything is stored or sent off the device.
   Result: **no data** (offline, no SDKs) or **collects data** (list exactly what, why,
   and which SDK).
5. Is a phone connected? (`adb devices`; adb is in the Android SDK's `platform-tools`.)
6. Candidate service-account keys: `python $SKILL/scripts/find_service_accounts.py`.
7. Gmail settings for the report: does `~/.play-release/gmail.env` exist?

## Phase 1 — Ask once, up front

One AskUserQuestion (split into two calls if you need more than 4 questions):
- **New app or update?** "New app on Play" or "Update to an app already on Play".
  For an update, also ask for the existing keystore file, alias and passwords, and
  the current highest versionCode.
- **Package name.** Offer: keep `<current>`, or a suggestion such as
  `com.<brand>.app`. It can never change after the first Play upload. Flag
  defaults like `com.example.*`, which Play rejects.
- **Public contact email** for the listing and privacy policy (the client's
  support address or the developer's). It's shown publicly.
- **GitHub.** Push to `main` (recommended, so the privacy policy URL works), push to a
  branch, or don't push. If pushing, also: set the secrets automatically (needs a
  GitHub token with "Secrets: Read and write", passed as env var `GITHUB_TOKEN`)
  or by hand.
- **Service account JSON** (the client's Play account). Offer the files found in
  Phase 0 by path and client_email, or "not created yet". In that case Phase 9
  walks them through it.
- **Report email recipient**: the developer, or the developer and the client.
- **Privacy policy hosting**, only if the repo is private: their own website URL,
  making the repo public, or a free policy host (they paste the URL back).

Also derive, then confirm in the same batch only if unsure: Play title (≤30 chars),
category, brand colours (from the theme's seed or primary colour and the icon).

## Phase 2 — Package name

`python $SKILL/scripts/rename_package.py . <new.id>`, after a `--dry-run` first.
Fix anything it lists under "Old ID still appears in". If it warns about
`google-services.json` or Firebase files, stop and tell the user. The new package
needs to be added in Firebase and the config regenerated
(`flutterfire configure`). Ask them to do it, then continue.

## Phase 3 — Signing

- New app: `python $SKILL/scripts/setup_signing.py . --app-name "<Name>" --org "<Client>"`.
  It generates `android/app/upload-keystore.jks` with a random password, writes
  `android/key.properties`, patches Gradle (release signing with CI env-var fallback,
  R8 on), git-ignores the secrets, and **backs the key and credentials up to
  `~/play-release-vault/<package>/`**. Tell the user to also keep the vault folder
  somewhere safe; per client, it's the only copy.
- Update: put the client's keystore at `android/app/upload-keystore.jks`, write
  `android/key.properties` by hand (storeFile is relative to `android/app/`), then
  run the same script. It keeps an existing keystore and key.properties.
- If R8 breaks the release build (missing classes, reflection crashes), add keep
  rules in `android/app/proguard-rules.pro`. As a last resort, rerun with `--no-minify`.

### Phase 3b — Back up the keystore to Google Drive (required whenever a keystore is created)

Do this every time `setup_signing.py` prints `keystore: generated`. Also offer it
when the user supplied an existing client keystore that isn't in Drive yet.

1. **Is Google Drive connected?** Run ToolSearch for `google drive`. You need the
   Drive `search_files` and `create_file` tools (e.g.
   `mcp__claude_ai_Google_Drive__search_files` / `__create_file`).
   - **Not connected:** tell the user, plainly, that it's good to connect Google
     Drive to Claude (claude.ai → Settings → Connectors → Google Drive) so every
     new keystore is backed up automatically. Until then, they should save the
     keystore somewhere safe by hand. Give the local path and the vault copy in
     `~/play-release-vault/<package>/`. Then continue with the release.
2. **Get the upload details:**
   `python $SKILL/scripts/keystore_drive_info.py . --app-name "<App name>"`.
   It prints JSON with `title`, `contentMimeType` and `base64Content`. The title
   follows the user's required format, `<app_name>_<keyAlias>_<storeFile>_<keyPassword>`,
   for example `Tippora_upload_upload-keystore.jks_<password>`. It contains the
   password, so use it only in the Drive call. Never repeat it in chat, commits or
   other files.
3. **Find or create the folder.** `search_files` with
   `title = 'Key Stores' and mimeType = 'application/vnd.google-apps.folder' and trashed = false`.
   Use the folder it returns. If there are several, prefer the one owned by the
   user in My Drive. If there are none, `create_file` with
   `title: "Key Stores"`, `contentMimeType: "application/vnd.google-apps.folder"`.
4. **Skip duplicates.** `search_files` with `parentId = '<folderId>' and title = '<title>'`.
   If it's already there, report that and stop.
5. **Upload.** `create_file` with:
   - `title`: the title from step 2
   - `parentId`: the folder ID
   - `base64Content`: the `sha256:<hex>:<path>` file reference from step 2. Pass
     it exactly as printed; the connector reads the file itself, so never paste
     base64 yourself.
   - `contentMimeType: "application/octet-stream"`, `disableConversionToGoogleType: true`
6. **Confirm** the returned file's size matches `size_bytes`, then tell the user it's
   in Drive → Key Stores, giving the file's view URL but not its title.
7. Tick "Keystore backed up to Google Drive" in `.release/progress.md` (or "Drive not
   connected — user told to back up manually").

## Phase 4 — Build and verify

1. `flutter analyze` and `flutter test`. If they fail, fix or report; don't skip.
2. `flutter build appbundle --release` (allow 10 minutes; run it in the background).
3. Check the signature: `jarsigner -verify -verbose:summary -certs <aab>` must show the
   upload certificate's CN, not `CN=Android Debug`. The certificate-chain and
   timestamp warnings are normal for upload keys.
4. A version: if this is an update, `version:` +build must exceed the highest
   versionCode already on Play.

## Phase 5 — CI/CD and cloud control files

`python $SKILL/scripts/install_ci.py . --app-name "<Name>" [--version-offset N]`.
For an update, N must be more than the highest versionCode already on Play.
It writes:
- `.github/workflows/android-release.yml`: one workflow for everything Play. It
  is driven by a **command** in a commit message pushed to any branch, or by a tag:

  | Command | Commit message | Tag |
  |---|---|---|
  | test | `[play: test]` | `play-test-<n>` |
  | release | `[play: release 1.2.3 alpha]` (+ `draft`) | `v1.2.3`, `v1.2.3-beta` |
  | status | `[play: status]` | `play-status-<n>` |
  | listing | `[play: listing]` | `play-listing-<n>` |
  | promote | `[play: promote alpha production]` | `play-promote-alpha-production-<n>` |

  A release runs analyze and tests, builds the signed AAB (versionCode = run
  number + offset) and attaches it to a GitHub Release. Then it uploads to the
  track and emails the report if the Gmail secrets exist. A release from a
  non-main branch fast-forwards main when possible. Every run writes its
  result to `STATUS.md` on the **`ci-status` branch**, which is how a cloud
  session reads results with plain git. Commit messages matter because a cloud
  session may only be allowed to push its own branch, not tags.
- `tool/release/` (ci.py, play_api.py, send_release_email.py): the scripts the
  workflow runs. They're in the repo so a cloud session has them.
- `tool/cloud/setup.sh`: installs the same Flutter version in a cloud environment.
- `CLAUDE.md`: a "Google Play releases" section between markers that teaches
  any future session the commands, how to wait for `ci-status`, what to ask the
  user before production, and what never to commit. If the project already has
  a CLAUDE.md, the rest is kept.
- `docs/RELEASING.md`.

Secrets: ANDROID_KEYSTORE_BASE64, ANDROID_KEYSTORE_PASSWORD, ANDROID_KEY_ALIAS,
ANDROID_KEY_PASSWORD, PLAY_SERVICE_ACCOUNT_JSON, plus optional GMAIL_SENDER,
GMAIL_APP_PASSWORD and REPORT_RECIPIENT for the CI email.

## Phase 6 — Store graphics

1. Copy `$SKILL/templates/screenshots_test.dart` to `tool/store/screenshots_test.dart`.
   Fill in `{{APP_IMPORT}}` and `{{APP_WIDGET}}` (the root widget, e.g. `const MyApp()`),
   and write the scenes:
   - **Phone:** 2–8 scenes named `NN_<slug>` that show the app's best screens with
     realistic data. Mix light and dark themes if the app has both.
   - **Foldable** (in the `foldable` group): use the `foldUnfolded1x1`,
     `foldUnfolded4x3` and `foldFolded10x16` sizes (all required) and optionally
     `foldUnfolded3x4`. Name them `foldable/NN_<slug>`.
   Drive the UI with the app's own keys, controllers or tester taps.
2. Run `flutter test tool/store/screenshots_test.dart`, then **Read each raw PNG**.
   Black boxes instead of text mean a TextStyle names no fontFamily. Fix the app by
   basing it on `Theme.of(context).textTheme.*` (no visual change on devices), then
   rerun the app's own tests.
3. Write `store/android/store_config.json`: app_name, tagline, icon (a square source of
   at least 512 px, usually the launcher icon's source), colours and phone_captions (short,
   benefit-led, 2 lines, ~20 characters per line). Then run
   `python $SKILL/scripts/compose_store_assets.py .` It produces the icon, feature
   graphic, captioned phone shots and checked foldable shots. **Read them all.**

## Phase 7 — Listing, privacy policy, Play Console answers

1. `store/android/listing.json`:
   `{app_name, package_name, category, tags, contact_email, privacy_policy_url,
   service_account_email (the key JSON's client_email; the report email shows it
   as the user to add in Play Console), release_track: "Internal testing", short_description (≤80), full_description
   (≤4000, plain text, • bullets, no ALL-CAPS spam, no "best/#1" claims, no
   competitor names), release_notes (≤500)}`. Every feature you claim must exist in the code.
2. Privacy policy at `docs/privacy-policy.md`:
   - **No data:** fill in `$SKILL/templates/privacy-policy-no-data.md`.
   - **Collects data:** write a tailored policy covering what is collected, why,
     which SDKs (link their policies), retention, deletion requests, children,
     contact. Mark any assumptions and list them for the user to confirm.
   - URL: public repo + push to main →
     `https://github.com/<owner>/<repo>/blob/main/docs/privacy-policy.md`.
     Otherwise use the URL from Phase 1.
3. `store/android/play-console-answers.md`: for no-data apps, fill in
   `$SKILL/templates/play-console-answers-no-data.md`. Otherwise write the answers
   from the audit. Data safety: each data type, whether it's collected or shared,
   the purpose, whether it's optional, and that it's encrypted in transit. Ads:
   Yes if there's an ads SDK. App access: provide test credentials if there's a login.
   Target audience: 18+ unless the app is for children, which brings the Families
   policy into play.

## Phase 8 — Commit, push, secrets

Only as agreed in Phase 1:
1. `git add -A`, then check the staged list. **Nothing** matching `.env`,
   `key.properties`, `*.jks`, a service-account JSON or `.release/` may be included.
   Leave out unrelated editor files. Commit with a descriptive message plus the
   attribution line from the system reminder. Push.
2. Check the privacy URL returns HTTP 200.
3. Secrets: `GITHUB_TOKEN=... python $SKILL/scripts/set_github_secrets.py . <key.json> [--report-to a@x.com,b@y.com]`
   (needs `pip install pynacl requests`; ask before installing). It also sets
   the 3 Gmail secrets from `~/.play-release/gmail.env` when that file exists, so
   CI emails each release (pass `--report-to` for the Phase 1 recipients), and
   REPORT_SITE_URL + REPORT_UPLOAD_TOKEN when the app is on the report site
   (Phase 11, so register the app there first). Without
   a token, give the user the table of secrets (5 required, 3 optional email) and
   this PowerShell one-liner:
   `[Convert]::ToBase64String([IO.File]::ReadAllBytes("android\app\upload-keystore.jks")) | Set-Clipboard`

## Phase 9 — Play Console (the user's part) + API

Run `python $SKILL/scripts/play_api.py check . <key.json>`. Until it prints READY,
show the user the FIX line and the matching steps below, then ask "Done?" with
AskUserQuestion and run the check again:
1. **Service account** (if they don't have one): Google Cloud Console → create a project
   → enable the *Google Play Android Developer API* → IAM → Service accounts →
   create → Keys → Add key → JSON (lands in Downloads). Then Play Console → Users and
   permissions → Invite the `client_email` → app access + release permissions.
2. **Create the app** in Play Console with the exact package name.
3. **First upload by hand.** Testing → Internal testing → Create release → upload
   `build/app/outputs/bundle/release/app-release.aab` → accept Play App Signing →
   roll out. The API can't create an app's first build.
4. **App content forms** from `store/android/play-console-answers.md`, and the
   privacy policy URL.

Once READY: `python $SKILL/scripts/play_api.py upload . <key.json> --dry-run`, then
run it without `--dry-run`. Then remind the user to upload `store/android/foldable/*`
by hand (Main store listing → Foldable screenshots); the API has no slot for them.

## Phase 10 — Cloud control (release from the phone)

This makes the repo usable from a Claude Code cloud session in the Claude phone
app. Skip it only if the user chose not to push in Phase 1.

1. **Prove the CI loop yourself first.** Push a status command and wait for its
   result on `ci-status`. Use the polling loop in the project's CLAUDE.md, run in
   the background, about 2 minutes:
   `git commit --allow-empty -m "Check Play access from CI [play: status]" && git push`.
   It must end `outcome: success` and list the Play tracks. If it fails, fix it
   now: secrets missing, service account permissions, or the workflow not
   starting. The user can't debug this from a phone.
2. **Claude GitHub App.** Ask the user to open
   https://github.com/apps/claude/installations/new, choose the account, then
   **Only select repositories** → this repo (add it to an existing installation
   if Claude is already installed) → Install/Save. Installing approves access,
   so the user clicks it, not you. If the built-in browser is signed in to GitHub,
   you can open the page for them and check the result afterwards.
3. **Cloud environment.** Tell the user: Claude app → **Code** → connect GitHub
   → pick the repo → create an environment. The defaults are fine. Optionally
   add `bash tool/cloud/setup.sh` as its setup script so sessions start with Flutter.
4. **First phone test.** Suggest they start a session on the repo and ask
   *"What's on Play right now?"*. The session should send `[play: status]` and
   report the tracks. Ask "Done?" with AskUserQuestion. If it worked, tick the
   phase. If not, read `HISTORY.md` on `ci-status` and the Actions run to see why.
5. Tick "Cloud control ready" in `.release/progress.md`.

## Phase 11 — Email report

**Report site first.** When `~/.play-release/report-site.env` exists (the
user's own password-protected site, see `$SKILL/server/README.md`), register the
app once: `python $SKILL/scripts/report_site.py add-app .`. It prints the page
link (e.g. `https://huzaifakhan.com/apps/tippora`) and saves the page password
and the app's upload token in `~/play-release-vault/<package>/report-site.env`.
Never print the password into the chat; tell the user where it is saved and that
they send it to the client once, outside the email. Then (re)run
`set_github_secrets.py` so CI publishes too. From then on every report is
published to the site with copy buttons, graphics and the `.aab`, and the email
is a short notice with the link. If publishing fails the full email goes out
instead. `--full-email` forces the old full email.

From the project folder:
`python $SKILL/scripts/send_release_email.py --no-bump --service-account <key.json> [--to a@x.com,b@y.com]`.
The report shows the Play service account email (the key's `client_email`) and
whether it already has access to the app. If it doesn't, the email flags it to
be added as a user in Play Console → Users and permissions. Without a key file,
it falls back to `service_account_email` in listing.json.
Do a `--dry-run` first if anything changed. Gmail settings come from
`~/.play-release/gmail.env` (copy `$SKILL/templates/gmail.env.example`; it needs a
Google app password from https://myaccount.google.com/apppasswords). If it's
missing, ask the user for the sender address and app password, write the file, and
don't echo the password. Bundles over 20 MB aren't attached (normal for AABs with
debug symbols). Say so.

## Phase 12 — Hand-off

Tell the user, briefly:
- what's done, with links: commit, privacy URL, vault path
- what's still theirs to do, if anything, as a numbered list
- how to ship from now on, from the phone: open a Claude session on the repo
  and say what they want, e.g. "release 1.0.1 to closed testing", "what's on
  Play?", "promote closed testing to production", "update the screenshots".
  From the laptop: `git tag v1.0.1 && git push origin v1.0.1`, or a commit with
  `[play: release 1.0.1 alpha]`. Results are on the `ci-status` branch.
- risks you noticed: R8, Firebase config, claims you couldn't verify

## Known pitfalls

| Symptom | Cause and fix |
|---|---|
| Report site: `HTTP 413` or "larger than upload_max_filesize" | Raise `upload_max_filesize` and `post_max_size` in cPanel → MultiPHP INI Editor (128M), then `report_site.py health`. |
| Report site: "expected JSON, got ..." | The site isn't installed at REPORT_SITE_URL, or `.htaccess` rewriting is off. Rerun `server/deploy.sh` in the hosting Terminal. |
| `BoxConstraints has a negative minimum width` on launch | The first frame can be 0 px wide. Clamp computed widths with `math.max(0, …)`. |
| Play: "Only releases with status draft may be created on draft app" | No release has been rolled out yet. Run the workflow by hand with status `draft`, or roll out the manual internal release first. |
| API 403 "has not been used in project" | Enable the Play Developer API in that Cloud project and wait a few minutes. |
| API 404 "Package not found" | The app isn't created, the first AAB wasn't uploaded by hand, or the service account isn't invited. |
| Screenshots show black bars instead of text | A TextStyle names no fontFamily. Base it on the theme's text theme. |
| Solid black outlines around buttons and cards in screenshots | Tests draw elevation as outlines. The template's `capture()` paints real shadows; keep it. |
| DEBUG ribbon in screenshots | The template's `start()` sets `WidgetsApp.debugAllowBannerOverride = false`; keep it. |
| `rename_package.py` leaves iOS on the old ID | Fixed: it now also detects the Apple ID spelling (`com.x.myApp` vs `com.x.my_app`). Still grep for leftovers. |
| "Too many elements" on a key | AnimatedSwitcher is showing two copies. Target a different widget. |
| Phone screenshot rejected | The long side must be ≤ 2× the short side (1080×2340 phone captures need cropping). |
| versionCode already used | Raise `VERSION_OFFSET` in the workflow (or `--version-offset`) above Play's highest. |
| A command push started nothing | The message must contain `[play: ...]` exactly, in the newest commit of the push. Tags must match `v1.2.3[-track][-draft]` or `play-*`. Check the Actions tab. |
| No `ci-status` branch after a run | The workflow lacks `contents: write`, or the repo's Actions setting limits GITHUB_TOKEN. Settings → Actions → General → Workflow permissions → Read and write. |
| Cloud session can't push tags | Expected: its git proxy may allow only its own branch. Use the commit-message command instead. |
| Cloud session can't push a change to `.github/workflows/` | The Claude GitHub App needs the Workflows permission. Accept the updated permissions on GitHub, or make that change from the laptop. |
| `fast-forward main` says diverged | main moved after the session branched. Merge the session's branch (PR) on GitHub. |
