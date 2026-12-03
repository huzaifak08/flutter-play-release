#!/usr/bin/env bash
# Installs Flutter {{FLUTTER_VERSION}} (the version CI uses) in a Claude Code cloud
# environment, so a session started from the Claude phone app can run
# `flutter analyze` and `flutter test` itself.
#
# Use it either way:
#   - a session runs it when `flutter` is missing:  bash tool/cloud/setup.sh
#   - or paste `bash tool/cloud/setup.sh` into the cloud environment's setup
#     script (Claude app -> Code -> environment settings) so it's ready at start.
#
# There's no Android SDK in the cloud, so the signed .aab is only built by
# GitHub Actions (.github/workflows/android-release.yml).
set -euo pipefail

VERSION="{{FLUTTER_VERSION}}"
DIR="$HOME/flutter"

if [ -x "$DIR/bin/flutter" ] && "$DIR/bin/flutter" --version 2>/dev/null | grep -q "Flutter $VERSION"; then
  echo "Flutter $VERSION already installed in $DIR"
else
  rm -rf "$DIR"
  echo "Downloading Flutter $VERSION..."
  git clone --quiet --depth 1 --branch "$VERSION" https://github.com/flutter/flutter.git "$DIR"
fi

export PATH="$DIR/bin:$PATH"
if ! grep -qs 'flutter/bin' "$HOME/.bashrc"; then
  echo 'export PATH="$HOME/flutter/bin:$PATH"' >> "$HOME/.bashrc"
fi

flutter config --no-analytics >/dev/null 2>&1 || true
flutter --version

# Fetch the app's packages when run from inside the repo.
if [ -f pubspec.yaml ]; then
  flutter pub get
fi
echo "Ready. In a new shell, or now: export PATH=\"\$HOME/flutter/bin:\$PATH\""
