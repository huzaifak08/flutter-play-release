<?php
/*
 * Admin commands for the release report site. Run in cPanel -> Terminal:
 *
 *   php ~/flutter-play-release/server/admin.php init              create the admin token (once)
 *   php ~/flutter-play-release/server/admin.php init --rotate     replace the admin token
 *   php ~/flutter-play-release/server/admin.php list              apps, their releases and latest version
 *   php ~/flutter-play-release/server/admin.php password <app>    give an app a new password
 *   php ~/flutter-play-release/server/admin.php token <app>       give an app a new upload token
 *   php ~/flutter-play-release/server/admin.php delete <app> --yes
 *
 * Apps are normally created from the laptop by the skill (report_site.py
 * add-app), using the admin token. Secrets are shown once and stored as hashes.
 * Storage defaults to ~/app-reports; override with REPORTS_STORAGE.
 */
declare(strict_types=1);

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit;
}

$storage = rtrim(getenv('REPORTS_STORAGE') ?: (getenv('HOME') . '/app-reports'), '/');

function out(string $s = ''): void
{
    fwrite(STDOUT, $s . PHP_EOL);
}

function die_with(string $s): never
{
    fwrite(STDERR, $s . PHP_EOL);
    exit(1);
}

function read_json_file(string $path): ?array
{
    if (!is_file($path)) {
        return null;
    }
    $d = json_decode((string)file_get_contents($path), true);
    return is_array($d) ? $d : null;
}

function write_json_file(string $path, array $data): void
{
    if (!is_dir(dirname($path))) {
        mkdir(dirname($path), 0700, true);
    }
    file_put_contents($path, json_encode($data, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE), LOCK_EX);
    chmod($path, 0600);
}

function password_words(): string
{
    $alphabet = 'abcdefghjkmnpqrstuvwxyz23456789';
    $groups = [];
    for ($g = 0; $g < 4; $g++) {
        $group = '';
        for ($i = 0; $i < 5; $i++) {
            $group .= $alphabet[random_int(0, strlen($alphabet) - 1)];
        }
        $groups[] = $group;
    }
    return implode('-', $groups);
}

function load_app_or_die(string $storage, string $slug): array
{
    $app = preg_match('/^[a-z0-9][a-z0-9-]{0,62}$/', $slug) ? read_json_file("$storage/apps/$slug/app.json") : null;
    if (!$app) {
        die_with("No app called '$slug'. See: php admin.php list");
    }
    return $app;
}

$cmd = $argv[1] ?? '';
$arg = $argv[2] ?? '';
$flags = array_slice($argv, 2);

switch ($cmd) {
    case 'init':
        $file = "$storage/admin.json";
        $existing = read_json_file($file);
        if ($existing && !in_array('--rotate', $flags, true)) {
            die_with("Already set up. To replace the admin token: php admin.php init --rotate");
        }
        if (!is_dir("$storage/apps")) {
            mkdir("$storage/apps", 0700, true);
        }
        $token = bin2hex(random_bytes(32));
        write_json_file($file, [
            'token_hash' => hash('sha256', $token),
            // Keep the cookie secret on rotation so people stay signed in.
            'cookie_secret' => $existing['cookie_secret'] ?? bin2hex(random_bytes(32)),
            'created' => $existing['created'] ?? gmdate('c'),
            'rotated' => $existing ? gmdate('c') : null,
        ]);
        out('Admin token (shown once, copy it now):');
        out();
        out("  $token");
        out();
        out('On your laptop, put it in ~/.play-release/report-site.env:');
        out('  REPORT_SITE_URL=https://<your domain>/apps');
        out("  REPORT_ADMIN_TOKEN=<the token above>");
        out('Then clear this Terminal (type: clear).');
        break;

    case 'list':
        $apps = glob("$storage/apps/*/app.json") ?: [];
        if (!$apps) {
            out('No apps yet.');
            break;
        }
        foreach ($apps as $f) {
            $a = read_json_file($f);
            $dir = dirname($f);
            $count = count(glob("$dir/releases/*/report.json") ?: []);
            $latest = trim((string)@file_get_contents("$dir/latest.txt")) ?: '-';
            out(sprintf('%-24s %-34s %3d release(s), latest %s', $a['slug'], $a['package'], $count, $latest));
        }
        break;

    case 'password':
    case 'token':
        $app = load_app_or_die($storage, $arg);
        if ($cmd === 'password') {
            $secret = password_words();
            $app['password_hash'] = password_hash($secret, PASSWORD_DEFAULT);
            $label = 'New password (everyone signed in is signed out)';
        } else {
            $secret = bin2hex(random_bytes(32));
            $app['token_hash'] = hash('sha256', $secret);
            $label = 'New upload token (update REPORT_UPLOAD_TOKEN in the app repo\'s GitHub secrets and the laptop vault)';
        }
        $app['rotated'] = gmdate('c');
        write_json_file("$storage/apps/{$app['slug']}/app.json", $app);
        out("$label for {$app['slug']}:");
        out();
        out("  $secret");
        break;

    case 'delete':
        $app = load_app_or_die($storage, $arg);
        if (!in_array('--yes', $flags, true)) {
            die_with("This deletes {$app['slug']} and all its reports and bundles. Add --yes to confirm.");
        }
        $dir = "$storage/apps/{$app['slug']}";
        $it = new RecursiveIteratorIterator(new RecursiveDirectoryIterator($dir, FilesystemIterator::SKIP_DOTS),
            RecursiveIteratorIterator::CHILD_FIRST);
        foreach ($it as $f) {
            $f->isDir() ? rmdir($f->getPathname()) : unlink($f->getPathname());
        }
        rmdir($dir);
        out("Deleted {$app['slug']}.");
        break;

    default:
        out(trim(preg_replace('/^ \* ?/m', '', explode('*/', explode('/*', file_get_contents(__FILE__), 2)[1])[0])));
        exit($cmd === '' ? 0 : 1);
}
