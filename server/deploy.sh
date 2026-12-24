#!/usr/bin/env bash
# Installs or updates the release report site on cPanel hosting.
# Run it in cPanel -> Terminal:
#
#   git clone https://github.com/huzaifak08/flutter-play-release.git ~/flutter-play-release   (first time)
#   git -C ~/flutter-play-release pull                                                        (updates)
#   bash ~/flutter-play-release/server/deploy.sh
#
# The code stays in ~/flutter-play-release/server (not web-reachable).
# public_html/apps only gets a tiny index.php that loads it, plus .htaccess.
# Reports are stored in ~/app-reports, outside public_html.
#
# Override the defaults with REPORTS_PUBLIC, REPORTS_STORAGE or REPORTS_BASE.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
PUBLIC="${REPORTS_PUBLIC:-$HOME/public_html/apps}"
STORAGE="${REPORTS_STORAGE:-$HOME/app-reports}"
BASE="${REPORTS_BASE:-/apps}"

php -v >/dev/null 2>&1 || { echo "php isn't on PATH in this Terminal."; exit 1; }
php -r 'exit(PHP_VERSION_ID >= 80100 ? 0 : 1);' || { echo "PHP 8.1 or newer is needed (cPanel -> MultiPHP Manager)."; exit 1; }
php -l "$HERE/app.php" >/dev/null

mkdir -p "$PUBLIC" "$STORAGE/apps" "$STORAGE/ratelimit"
chmod 700 "$STORAGE"
# Belt and braces: if the storage folder were ever under public_html, refuse web access.
printf 'Require all denied\nDeny from all\n' > "$STORAGE/.htaccess"

cat > "$PUBLIC/index.php" <<PHP
<?php
// Written by $HERE/deploy.sh. Update the site with:
//   git -C $(dirname "$HERE") pull && bash $HERE/deploy.sh
define('REPORTS_STORAGE', '$STORAGE');
define('REPORTS_BASE', '$BASE');
require '$HERE/app.php';
PHP
cp "$HERE/htaccess" "$PUBLIC/.htaccess"
chmod 644 "$PUBLIC/index.php" "$PUBLIC/.htaccess"

echo "Installed:"
echo "  site:    $PUBLIC  ->  https://<your domain>$BASE/<app>"
echo "  code:    $HERE"
echo "  reports: $STORAGE"
if [ ! -f "$STORAGE/admin.json" ]; then
  echo
  echo "Next, create the admin token (one time):"
  echo "  php $HERE/admin.php init"
fi
