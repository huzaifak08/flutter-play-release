#!/usr/bin/env python3
"""Set up release signing for a Flutter Android app.

    python setup_signing.py <project_dir> --app-name "My App" [--org "Client Ltd"]
        [--vault DIR] [--keytool PATH] [--no-minify]

Steps (each one is skipped if already done):
  1. Generates android/app/upload-keystore.jks (PKCS12, RSA 2048, 10000 days,
     alias "upload") with a random 32-char password.
  2. Writes android/key.properties (storeFile is relative to android/app/).
  3. Patches android/app/build.gradle(.kts) so release builds sign with the upload
     key from key.properties, or from env vars in CI (ANDROID_KEYSTORE_PATH,
     ANDROID_KEYSTORE_PASSWORD, ANDROID_KEY_ALIAS, ANDROID_KEY_PASSWORD), and fall
     back to debug keys when neither is present.
  4. Makes sure key.properties and *.jks are git-ignored.
  5. Backs up the keystore and its credentials to the vault folder
     (default ~/play-release-vault/<applicationId>/), outside the repo.
  6. For a newly generated keystore, prints a NEXT: line. Claude then backs the
     keystore up to Google Drive → "Key Stores" (SKILL.md Phase 3b).

Never prints the password. It lives in key.properties and the vault only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import secrets
import shutil
import string
import subprocess
import sys
from pathlib import Path

# Windows consoles default to cp1252; keep non-ASCII output (→, ×) from crashing.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


KTS_HEADER = "import java.io.FileInputStream\nimport java.util.Properties\n\n"
KTS_PROPS = '''// Release signing: read from android/key.properties locally, or from
// environment variables in CI. Never commit the keystore or key.properties.
val keystoreProperties = Properties().apply {
    val f = rootProject.file("key.properties")
    if (f.exists()) FileInputStream(f).use { load(it) }
}
fun signingValue(prop: String, env: String): String? =
    keystoreProperties.getProperty(prop) ?: System.getenv(env)

val releaseStoreFile = signingValue("storeFile", "ANDROID_KEYSTORE_PATH")
val hasReleaseSigning = releaseStoreFile != null

'''
KTS_SIGNING = '''    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                storeFile = file(releaseStoreFile!!)
                storePassword = signingValue("storePassword", "ANDROID_KEYSTORE_PASSWORD")
                keyAlias = signingValue("keyAlias", "ANDROID_KEY_ALIAS")
                keyPassword = signingValue("keyPassword", "ANDROID_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            // Falls back to debug keys when no release keystore is configured,
            // so `flutter run --release` still works on a dev machine.
            // Play rejects debug-signed bundles, so CI always sets the keystore.
            signingConfig = if (hasReleaseSigning) {
                signingConfigs.getByName("release")
            } else {
                signingConfigs.getByName("debug")
            }
            isMinifyEnabled = MINIFY
            isShrinkResources = MINIFY
        }
    }'''

GROOVY_PROPS = '''// Release signing: read from android/key.properties locally, or from
// environment variables in CI. Never commit the keystore or key.properties.
def keystoreProperties = new Properties()
def keystorePropertiesFile = rootProject.file("key.properties")
if (keystorePropertiesFile.exists()) {
    keystorePropertiesFile.withInputStream { keystoreProperties.load(it) }
}
def signingValue = { String prop, String env -> keystoreProperties.getProperty(prop) ?: System.getenv(env) }
def releaseStoreFile = signingValue("storeFile", "ANDROID_KEYSTORE_PATH")
def hasReleaseSigning = releaseStoreFile != null

'''
GROOVY_SIGNING = '''    signingConfigs {
        if (hasReleaseSigning) {
            release {
                storeFile file(releaseStoreFile)
                storePassword signingValue("storePassword", "ANDROID_KEYSTORE_PASSWORD")
                keyAlias signingValue("keyAlias", "ANDROID_KEY_ALIAS")
                keyPassword signingValue("keyPassword", "ANDROID_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            // Falls back to debug keys when no release keystore is configured.
            // Play rejects debug-signed bundles, so CI always sets the keystore.
            signingConfig hasReleaseSigning ? signingConfigs.release : signingConfigs.debug
            minifyEnabled MINIFY
            shrinkResources MINIFY
        }
    }'''


def find_block(text: str, header_re: str) -> tuple[int, int] | None:
    """(start, end) of a `name { ... }` block, matched by braces."""
    m = re.search(header_re, text, re.M)
    if not m:
        return None
    i = text.index("{", m.start())
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return m.start(), j + 1
    return None


def patch_gradle(gradle: Path, minify: bool) -> str:
    text = gradle.read_text(encoding="utf-8")
    if "keystoreProperties" in text:
        return "already configured"
    kts = gradle.suffix == ".kts"
    props, signing = (KTS_PROPS, KTS_SIGNING) if kts else (GROOVY_PROPS, GROOVY_SIGNING)
    signing = signing.replace("MINIFY", "true" if minify else "false")

    # Drop any existing signingConfigs block inside android { }.
    existing = find_block(text, r"^\s*signingConfigs\s*\{")
    if existing:
        text = text[:existing[0]].rstrip() + "\n" + text[existing[1]:]
    bt = find_block(text, r"^\s*buildTypes\s*\{")
    if bt:
        text = text[:bt[0]] + "\n" + signing + text[bt[1]:]
    else:
        android = find_block(text, r"^android\s*\{")
        if not android:
            sys.exit(f"Couldn't find the android {{ }} block in {gradle}")
        end = android[1] - 1
        text = text[:end].rstrip() + "\n\n" + signing + "\n" + text[end:]

    android_m = re.search(r"^android\s*\{", text, re.M)
    text = text[:android_m.start()] + props + text[android_m.start():]
    if kts:
        for imp in ("import java.io.FileInputStream", "import java.util.Properties"):
            if imp not in text:
                text = imp + "\n" + text
        if not text.startswith("import"):
            text = KTS_HEADER + text
    else:
        text = text.replace("// TODO: Add your own signing config for the release build.\n", "")
    gradle.write_text(text, encoding="utf-8")
    return "patched"


def find_keytool(explicit: str | None) -> str:
    if explicit:
        return explicit
    found = shutil.which("keytool")
    if found:
        return found
    for base in (Path("C:/Program Files/Android/Android Studio/jbr/bin"),
                 Path("C:/Program Files/Android/Android Studio/jre/bin"),
                 Path("/Applications/Android Studio.app/Contents/jbr/Contents/Home/bin")):
        for name in ("keytool.exe", "keytool"):
            if (base / name).exists():
                return str(base / name)
    sys.exit("keytool not found. Install a JDK 17 or pass --keytool <path>.")


def ensure_gitignore(android_dir: Path) -> None:
    gi = android_dir / ".gitignore"
    text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    add = [line for line in ("key.properties", "**/*.keystore", "**/*.jks") if line not in text]
    if add:
        with gi.open("a", encoding="utf-8") as f:
            f.write("\n# Release signing - never commit\n" + "\n".join(add) + "\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--app-name", required=True)
    ap.add_argument("--org", help="organisation for the certificate (defaults to app name)")
    ap.add_argument("--vault", help="backup folder (default ~/play-release-vault/<applicationId>)")
    ap.add_argument("--keytool")
    ap.add_argument("--no-minify", action="store_true")
    a = ap.parse_args()

    root = Path(a.project).resolve()
    android = root / "android"
    app_dir = android / "app"
    gradle = next((app_dir / n for n in ("build.gradle.kts", "build.gradle")
                   if (app_dir / n).exists()), None)
    if not gradle:
        sys.exit("android/app/build.gradle(.kts) not found")
    app_id = re.search(r"""applicationId\s*=?\s*["']([^"']+)["']""",
                       gradle.read_text(encoding="utf-8")).group(1)

    keystore = app_dir / "upload-keystore.jks"
    props = android / "key.properties"
    password = None
    created = False

    if props.exists():
        print("key.properties: exists, keeping it")
        m = re.search(r"^storePassword=(.+)$", props.read_text(encoding="utf-8"), re.M)
        password = m.group(1).strip() if m else None
    if keystore.exists():
        print(f"keystore: {keystore.relative_to(root)} exists, keeping it")
        if not password:
            sys.exit("A keystore exists but key.properties is missing. Ask the user for the "
                     "keystore password and alias, then write android/key.properties by hand.")
    else:
        if props.exists():
            sys.exit("key.properties exists but the keystore it points to is missing. "
                     "Find the original keystore; don't generate a new one over it.")
        alphabet = string.ascii_letters + string.digits
        password = "".join(secrets.choice(alphabet) for _ in range(32))
        dname = f"CN={a.app_name}, O={a.org or a.app_name}"
        subprocess.run([find_keytool(a.keytool), "-genkeypair", "-keystore", str(keystore),
                        "-storetype", "PKCS12", "-keyalg", "RSA", "-keysize", "2048",
                        "-validity", "10000", "-alias", "upload",
                        "-storepass", password, "-keypass", password, "-dname", dname],
                       check=True, capture_output=True)
        print(f"keystore: generated {keystore.relative_to(root)} ({dname})")
        created = True
        props.write_text(
            "# Local release signing - DO NOT COMMIT (git-ignored).\n"
            "# storeFile is relative to android/app/.\n"
            f"storePassword={password}\nkeyPassword={password}\n"
            "keyAlias=upload\nstoreFile=upload-keystore.jks\n", encoding="utf-8")
        print("key.properties: written")

    (android / "key.properties.example").write_text(
        "# Copy to android/key.properties (git-ignored) for local release builds.\n"
        "# storeFile is relative to android/app/.\n"
        "storePassword=CHANGE_ME\nkeyPassword=CHANGE_ME\nkeyAlias=upload\n"
        "storeFile=upload-keystore.jks\n", encoding="utf-8")

    print("gradle:", patch_gradle(gradle, minify=not a.no_minify))
    ensure_gitignore(android)

    vault = Path(a.vault).expanduser() if a.vault else Path.home() / "play-release-vault" / app_id
    vault.mkdir(parents=True, exist_ok=True)
    shutil.copy2(keystore, vault / keystore.name)
    (vault / "credentials.txt").write_text(
        f"App: {a.app_name}\nPackage: {app_id}\nProject: {root}\n"
        f"Keystore: {keystore.name}\nAlias: upload\nStore password: {password}\n"
        f"Key password: {password}\nBacked up: {dt.date.today().isoformat()}\n",
        encoding="utf-8")
    print(f"vault: keystore + credentials backed up to {vault}")
    if created:
        print("NEXT: new keystore - back it up to Google Drive (SKILL.md Phase 3b): "
              f'python keystore_drive_info.py "{root}" --app-name "{a.app_name}"')


if __name__ == "__main__":
    main()
