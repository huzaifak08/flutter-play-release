# Play Console answers for {{APP_NAME}}

Answers for the Play Console forms the API can't fill in. They're based on what the
app actually does: it works fully offline, needs no permissions or account, and has
no ads, analytics or third-party SDKs.

Play Console → {{APP_NAME}} → **Policy and programs → App content**, and
**Grow users → Store presence → Store settings**.

## Privacy policy
- URL: {{PRIVACY_URL}}

## App access
- **All functionality is available without special access**

## Ads
- **No, my app does not contain ads**

## Content rating (IARC questionnaire)
- Email: your contact email
- Category: **All Other App Types** (it's not a game, social or communication app)
- Answer **No** to every question: violence, sexuality, language, controlled
  substances, gambling, user-generated content or interaction, sharing location,
  digital purchases, unrestricted internet access.
- Expected result: **Everyone / PEGI 3 / USK 0**

## Target audience and content
- Target age groups: **18 and over**. Choosing only adult age groups avoids the
  extra Families policy review. {{AUDIENCE_NOTE}}
- Could your store listing unintentionally appeal to children? **No**

## Data safety
- Does your app collect or share any of the required user data types? **No**
- Is all of the user data collected by your app encrypted in transit?
  (Only asked if you answered Yes above. Skip it.)
- Do you provide a way for users to request that their data is deleted?
  (Only asked if you answered Yes above. Skip it.)
- Result shown on the store: "No data collected · No data shared with third parties"

## Government apps
- **No**

## Financial features
- **My app doesn't provide any financial features.** It only does arithmetic.
  It doesn't move money, lend money or connect to bank accounts.

## Health apps
- **My app does not have any health features**

## News apps
- **No**

## Store settings
- App or game: **App**
- Category: **{{CATEGORY}}**
- Tags: {{TAGS}}
- Contact email: your contact email (also set by the release skill through the Play API)

## Store listing (filled by API)
The release skill uploads these through the Play API (`play_api.py upload`):
- Name, short and full description: `store/android/listing.json`
- App icon 512×512: `store/android/icon-512.png`
- Feature graphic 1024×500: `store/android/feature-graphic.png`
- Phone screenshots 1080×1920: `store/android/phone/`

Upload by hand (the Play API has no foldable image type):
- Foldable screenshots: `store/android/foldable/`. In Main store listing → Foldable screenshots, use 1:1 and 4:3 unfolded, 10:16 folded, plus 3:4.

To regenerate the graphics after UI changes:
```sh
flutter test tool/store/screenshots_test.dart
python ~/.claude/skills/flutter-play-release/scripts/compose_store_assets.py .
```
