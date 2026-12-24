# Release report site

A small PHP app (no database, no framework) that shows each release report
behind a per-app password, at `https://<your domain>/apps/<app>`:

- copy buttons for app name, package, version, service account, title,
  contact email, privacy URL, descriptions and release notes
- icon, feature graphic and screenshots, full size on tap
- the `.aab` download (the newest 3 releases per app keep their bundle)
- the commits and the Play Console checklist
- older releases at `/apps/<app>/<version>`

Reports live outside `public_html` (`~/app-reports`) and are only served after
the password check. Passwords and tokens are stored as hashes. After 5 wrong
passwords a visitor is locked out for 15 minutes. Pages are `noindex` and there
is no list of apps.

## Install (cPanel → Terminal)

Needs PHP 8.1+ (cPanel → MultiPHP Manager) and, for bundles, `upload_max_filesize`
and `post_max_size` of 128M (MultiPHP INI Editor).

```bash
git clone https://github.com/huzaifak08/flutter-play-release.git ~/flutter-play-release
bash ~/flutter-play-release/server/deploy.sh
php ~/flutter-play-release/server/admin.php init
```

`init` prints the admin token once. On the laptop, create
`~/.play-release/report-site.env`:

```
REPORT_SITE_URL=https://huzaifakhan.com/apps
REPORT_ADMIN_TOKEN=<the token>
```

Check it: `python scripts/report_site.py health`.

Update the site later:

```bash
git -C ~/flutter-play-release pull && bash ~/flutter-play-release/server/deploy.sh
```

## Per app

From the Flutter project on the laptop:

```
python <skill>/scripts/report_site.py add-app .            # creates /apps/<slug>
python <skill>/scripts/set_github_secrets.py . <key.json>  # adds REPORT_SITE_URL + REPORT_UPLOAD_TOKEN
```

The page password and the upload token are saved in
`~/play-release-vault/<package>/report-site.env`. Send the password to the client
once, outside the release email. `report_site.py show . --password` prints it.

Each upload token can only add reports for its own app, so a leaked client repo
can't touch other apps or the rest of the site. The admin token stays on the
laptop.

## Admin commands (hosting Terminal)

```bash
php ~/flutter-play-release/server/admin.php list
php ~/flutter-play-release/server/admin.php password <app>   # new password, signs everyone out
php ~/flutter-play-release/server/admin.php token <app>      # new upload token (update the GitHub secret)
php ~/flutter-play-release/server/admin.php delete <app> --yes
php ~/flutter-play-release/server/admin.php init --rotate    # new admin token
```
