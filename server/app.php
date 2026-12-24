<?php
/*
 * Release report site for flutter-play-release.
 *
 *   https://<your site>/apps/<app>             latest release report (password page first)
 *   https://<your site>/apps/<app>/<version>   a specific release
 *   POST /apps/api/upload                      CI or laptop uploads a report (per-app token)
 *   POST /apps/api/apps                        create an app, or rotate its secrets (admin token)
 *   GET  /apps/api/health                      PHP limits and free disk (admin token)
 *
 * public_html/apps/index.php (written by deploy.sh) defines REPORTS_STORAGE and
 * REPORTS_BASE, then includes this file. Reports live in REPORTS_STORAGE,
 * outside the web folder, and are only served after the password check.
 * Passwords and tokens are stored as hashes only.
 */
declare(strict_types=1);

const KEEP_AABS = 3;          // keep the .aab of the newest N releases per app
const MAX_FAILS = 5;          // wrong passwords allowed per visitor per app...
const LOCK_SECONDS = 900;     // ...in this window, then locked out until it ends
const LOGIN_DAYS = 30;        // how long a correct password is remembered
const MAX_REPORT_BYTES = 2 * 1024 * 1024;
const ALLOWED_EXT = ['png', 'jpg', 'jpeg', 'webp', 'aab'];

// --------------------------------------------------------------------------- //
// Helpers
// --------------------------------------------------------------------------- //

function storage(string ...$parts): string
{
    return rtrim(REPORTS_STORAGE, '/') . ($parts ? '/' . implode('/', $parts) : '');
}

function read_json(string $path): ?array
{
    if (!is_file($path)) {
        return null;
    }
    $data = json_decode((string)file_get_contents($path), true);
    return is_array($data) ? $data : null;
}

function write_json(string $path, array $data): void
{
    if (!is_dir(dirname($path))) {
        mkdir(dirname($path), 0700, true);
    }
    $tmp = $path . '.tmp' . bin2hex(random_bytes(4));
    file_put_contents($tmp, json_encode($data, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE), LOCK_EX);
    rename($tmp, $path);
}

function h(mixed $s): string
{
    return htmlspecialchars((string)$s, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

function valid_slug(string $s): bool
{
    return (bool)preg_match('/^[a-z0-9][a-z0-9-]{0,62}$/', $s);
}

function valid_version(string $s): bool
{
    return (bool)preg_match('/^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$/', $s);
}

function safe_file_name(string $s): ?string
{
    $s = basename($s);
    $ext = strtolower(pathinfo($s, PATHINFO_EXTENSION));
    return preg_match('/^[A-Za-z0-9][A-Za-z0-9._+-]{0,120}$/', $s) && in_array($ext, ALLOWED_EXT, true) ? $s : null;
}

function token_hash(string $token): string
{
    return hash('sha256', $token);
}

function new_token(): string
{
    return bin2hex(random_bytes(32));
}

/** 4 groups of 5 easy-to-read characters, about 98 bits: abcde-fghjk-mnpqr-stuvw */
function new_password(): string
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

function is_https(): bool
{
    return (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off')
        || (($_SERVER['HTTP_X_FORWARDED_PROTO'] ?? '') === 'https');
}

function site_url(string $path = ''): string
{
    $host = $_SERVER['HTTP_HOST'] ?? 'localhost';
    return (is_https() ? 'https://' : 'http://') . $host . rtrim(REPORTS_BASE, '/') . $path;
}

function json_out(int $code, array $data): never
{
    http_response_code($code);
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store');
    echo json_encode($data, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    exit;
}

function request_token(): string
{
    // Some Apache setups drop the Authorization header, so X-Report-Token works too.
    $token = $_SERVER['HTTP_X_REPORT_TOKEN'] ?? '';
    if ($token === '') {
        $auth = $_SERVER['HTTP_AUTHORIZATION'] ?? $_SERVER['REDIRECT_HTTP_AUTHORIZATION'] ?? '';
        if (preg_match('/^Bearer\s+(\S+)$/', $auth, $m)) {
            $token = $m[1];
        }
    }
    return trim($token);
}

function admin_config(): ?array
{
    return read_json(storage('admin.json'));
}

function require_admin(): void
{
    $admin = admin_config();
    if (!$admin) {
        json_out(503, ['error' => 'Not set up yet: run admin.php init in the hosting Terminal.']);
    }
    $token = request_token();
    if ($token === '' || !hash_equals($admin['token_hash'], token_hash($token))) {
        json_out(401, ['error' => 'Admin token missing or wrong.']);
    }
}

function app_dir(string $slug): string
{
    return storage('apps', $slug);
}

function load_app(string $slug): ?array
{
    return valid_slug($slug) ? read_json(app_dir($slug) . '/app.json') : null;
}

function app_by_token(string $token): ?array
{
    if ($token === '') {
        return null;
    }
    $hash = token_hash($token);
    foreach (glob(storage('apps', '*', 'app.json')) ?: [] as $file) {
        $app = read_json($file);
        if ($app && hash_equals((string)($app['token_hash'] ?? ''), $hash)) {
            return $app;
        }
    }
    return null;
}

/** Characters, as Play Console counts them; works without the mbstring extension. */
function char_len(string $s): int
{
    return function_exists('mb_strlen') ? mb_strlen($s, 'UTF-8') : (int)preg_match_all('/./su', $s);
}

function human_size(int $bytes): string
{
    foreach (['B', 'KB', 'MB', 'GB'] as $unit) {
        if ($bytes < 1024 || $unit === 'GB') {
            return $unit === 'B' ? "$bytes B" : sprintf('%.1f %s', $bytes, $unit);
        }
        $bytes /= 1024;
    }
    return "$bytes B";
}

function ini_bytes(string $key): int
{
    $v = trim((string)ini_get($key));
    $n = (int)$v;
    return match (strtolower(substr($v, -1))) {
        'g' => $n * 1024 ** 3,
        'm' => $n * 1024 ** 2,
        'k' => $n * 1024,
        default => $n,
    };
}

function rrmdir(string $dir): void
{
    if (!is_dir($dir)) {
        return;
    }
    foreach (scandir($dir) ?: [] as $f) {
        if ($f === '.' || $f === '..') {
            continue;
        }
        $p = "$dir/$f";
        is_dir($p) && !is_link($p) ? rrmdir($p) : unlink($p);
    }
    rmdir($dir);
}

// --------------------------------------------------------------------------- //
// Login: signed cookie per app, invalidated when the password changes
// --------------------------------------------------------------------------- //

function cookie_name(array $app): string
{
    return 'apps_' . str_replace('-', '_', $app['slug']);
}

function login_signature(array $app, int $expires): string
{
    $admin = admin_config();
    return hash_hmac('sha256', $app['slug'] . '|' . $expires . '|' . $app['password_hash'], (string)($admin['cookie_secret'] ?? ''));
}

function logged_in(array $app): bool
{
    $cookie = $_COOKIE[cookie_name($app)] ?? '';
    if (!preg_match('/^(\d+)\.([0-9a-f]{64})$/', $cookie, $m)) {
        return false;
    }
    return (int)$m[1] > time() && hash_equals(login_signature($app, (int)$m[1]), $m[2]);
}

function set_login_cookie(array $app, bool $on): void
{
    $expires = $on ? time() + LOGIN_DAYS * 86400 : time() - 3600;
    setcookie(cookie_name($app), $on ? $expires . '.' . login_signature($app, $expires) : '', [
        'expires' => $expires,
        'path' => rtrim(REPORTS_BASE, '/') . '/' . $app['slug'],
        'secure' => is_https(),
        'httponly' => true,
        'samesite' => 'Lax',
    ]);
}

function limit_file(array $app): string
{
    return storage('ratelimit', hash('sha256', ($_SERVER['REMOTE_ADDR'] ?? '?') . '|' . $app['slug']) . '.json');
}

function lock_remaining(array $app): int
{
    $r = read_json(limit_file($app));
    if (!$r || time() - $r['first'] > LOCK_SECONDS || $r['count'] < MAX_FAILS) {
        return 0;
    }
    return LOCK_SECONDS - (time() - $r['first']);
}

function record_failure(array $app): void
{
    $file = limit_file($app);
    $r = read_json($file);
    if (!$r || time() - $r['first'] > LOCK_SECONDS) {
        $r = ['first' => time(), 'count' => 0];
    }
    $r['count']++;
    write_json($file, $r);
}

// --------------------------------------------------------------------------- //
// Releases
// --------------------------------------------------------------------------- //

function release_dir(array $app, string $version): string
{
    return app_dir($app['slug']) . '/releases/' . $version;
}

/** Newest first: [version => uploaded timestamp] */
function releases(array $app): array
{
    $out = [];
    foreach (glob(app_dir($app['slug']) . '/releases/*/report.json') ?: [] as $file) {
        $r = read_json($file);
        if ($r) {
            $out[basename(dirname($file))] = (int)($r['uploaded'] ?? filemtime($file));
        }
    }
    arsort($out);
    return $out;
}

function prune_bundles(array $app): void
{
    $i = 0;
    foreach (array_keys(releases($app)) as $version) {
        if ($i++ < KEEP_AABS) {
            continue;
        }
        foreach (glob(release_dir($app, $version) . '/files/*.aab') ?: [] as $aab) {
            unlink($aab);
        }
    }
}

// --------------------------------------------------------------------------- //
// API
// --------------------------------------------------------------------------- //

function api(string $action, string $method): never
{
    header('X-Robots-Tag: noindex, nofollow');
    if ($action === 'health' && $method === 'GET') {
        require_admin();
        json_out(200, [
            'ok' => true,
            'php' => PHP_VERSION,
            'upload_max_filesize' => ini_get('upload_max_filesize'),
            'post_max_size' => ini_get('post_max_size'),
            'memory_limit' => ini_get('memory_limit'),
            'max_execution_time' => ini_get('max_execution_time'),
            'disk_free' => human_size((int)disk_free_space(storage())),
            'apps' => count(glob(storage('apps', '*', 'app.json')) ?: []),
        ]);
    }
    if ($action === 'apps' && $method === 'POST') {
        require_admin();
        api_create_app();
    }
    if ($action === 'upload' && $method === 'POST') {
        api_upload();
    }
    json_out(404, ['error' => 'Unknown API call.']);
}

function api_create_app(): never
{
    $in = json_decode((string)file_get_contents('php://input'), true);
    if (!is_array($in)) {
        json_out(400, ['error' => 'Send a JSON body: {"slug", "name", "package", "rotate"}.']);
    }
    $slug = strtolower(trim((string)($in['slug'] ?? '')));
    $name = trim((string)($in['name'] ?? ''));
    $package = trim((string)($in['package'] ?? ''));
    if (!valid_slug($slug) || $name === '' || !preg_match('/^[A-Za-z0-9_.]+$/', $package)) {
        json_out(400, ['error' => 'Need slug (a-z, 0-9, -), name and package.']);
    }
    $existing = load_app($slug);
    if ($existing && $existing['package'] !== $package) {
        json_out(409, ['error' => "The address /$slug is already used by {$existing['package']}. Pick another slug."]);
    }
    if ($existing && empty($in['rotate'])) {
        json_out(200, ['exists' => true, 'url' => site_url("/$slug"),
            'note' => 'App already exists; its password and upload token are unchanged. Send rotate=true for new ones.']);
    }
    $password = new_password();
    $token = new_token();
    write_json(app_dir($slug) . '/app.json', [
        'slug' => $slug,
        'name' => $name,
        'package' => $package,
        'password_hash' => password_hash($password, PASSWORD_DEFAULT),
        'token_hash' => token_hash($token),
        'created' => $existing['created'] ?? gmdate('c'),
        'rotated' => $existing ? gmdate('c') : null,
    ]);
    json_out($existing ? 200 : 201, [
        'created' => !$existing,
        'rotated' => (bool)$existing,
        'url' => site_url("/$slug"),
        'password' => $password,
        'upload_token' => $token,
    ]);
}

function api_upload(): never
{
    $length = (int)($_SERVER['CONTENT_LENGTH'] ?? 0);
    if ($length > ini_bytes('post_max_size')) {
        json_out(413, ['error' => 'Upload is larger than post_max_size (' . ini_get('post_max_size') . ').']);
    }
    $app = app_by_token(request_token());
    if (!$app) {
        json_out(401, ['error' => 'Upload token missing or wrong.']);
    }
    $version = (string)($_POST['version'] ?? '');
    $reportJson = (string)($_POST['report'] ?? '');
    if (!valid_version($version)) {
        json_out(400, ['error' => 'Missing or invalid version.']);
    }
    if ($reportJson === '' || strlen($reportJson) > MAX_REPORT_BYTES) {
        json_out(400, ['error' => 'Missing or oversized report.']);
    }
    $report = json_decode($reportJson, true);
    if (!is_array($report)) {
        json_out(400, ['error' => 'report is not valid JSON.']);
    }

    // Stage everything, then swap it in, so a failed upload never leaves half a release.
    $final = release_dir($app, $version);
    $stage = $final . '.upload-' . bin2hex(random_bytes(4));
    mkdir($stage . '/files', 0700, true);
    $stored = [];
    $uploads = $_FILES['files'] ?? null;
    if ($uploads && is_array($uploads['name'])) {
        foreach ($uploads['name'] as $i => $original) {
            $err = $uploads['error'][$i];
            if ($err === UPLOAD_ERR_NO_FILE) {
                continue;
            }
            if ($err !== UPLOAD_ERR_OK) {
                rrmdir($stage);
                $why = in_array($err, [UPLOAD_ERR_INI_SIZE, UPLOAD_ERR_FORM_SIZE], true)
                    ? 'larger than upload_max_filesize (' . ini_get('upload_max_filesize') . ')' : "upload error $err";
                json_out(413, ['error' => "$original: $why"]);
            }
            $name = safe_file_name((string)$original);
            if (!$name) {
                rrmdir($stage);
                json_out(400, ['error' => "File not allowed: $original"]);
            }
            move_uploaded_file($uploads['tmp_name'][$i], "$stage/files/$name");
            $stored[$name] = filesize("$stage/files/$name");
        }
    }
    // Keep only file entries that were actually uploaded, with their real size.
    $files = [];
    foreach ((array)($report['files'] ?? []) as $f) {
        $name = is_array($f) ? (string)($f['name'] ?? '') : '';
        if (isset($stored[$name])) {
            $f['size'] = $stored[$name];
            $files[] = $f;
        }
    }
    $report['files'] = $files;
    $report['version'] = $version;
    $report['uploaded'] = time();
    write_json("$stage/report.json", $report);

    if (is_dir($final)) {
        rrmdir($final);
    }
    rename($stage, $final);
    file_put_contents(app_dir($app['slug']) . '/latest.txt', $version, LOCK_EX);
    prune_bundles($app);
    json_out(201, [
        'url' => site_url("/{$app['slug']}"),
        'release_url' => site_url("/{$app['slug']}/" . rawurlencode($version)),
        'files' => count($files),
    ]);
}

// --------------------------------------------------------------------------- //
// Pages
// --------------------------------------------------------------------------- //

function layout(string $title, string $body, int $code = 200): never
{
    http_response_code($code);
    header('Content-Type: text/html; charset=utf-8');
    header('Cache-Control: private, no-store');
    header("Content-Security-Policy: default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'");
    echo '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        . '<meta name="viewport" content="width=device-width, initial-scale=1">'
        . '<meta name="robots" content="noindex, nofollow"><title>' . h($title) . '</title>'
        . '<style>' . CSS . '</style></head><body>' . topbar() . $body . '<script>' . JS . '</script></body></html>';
    exit;
}

/** Brand bar: REPORTS_BRAND if index.php defines it, else the site's host name. */
function topbar(): string
{
    $brand = defined('REPORTS_BRAND') ? (string)constant('REPORTS_BRAND')
        : preg_replace('/^www\./', '', strtolower((string)($_SERVER['HTTP_HOST'] ?? '')));
    return '<div class="topbar glass"><a class="brand" href="/"><span class="logo"></span>' . h($brand) . '</a>'
        . '<span class="topbar-label">Release reports</span></div>';
}

function not_found(): never
{
    layout('Not found', '<main class="narrow"><div class="glass login"><h1>Not found</h1><p class="muted">There is nothing at this address.</p></div></main>', 404);
}

function login_page(array $app, string $error, int $code = 200): never
{
    $wait = lock_remaining($app);
    $form = $wait
        ? '<p class="error">Too many wrong passwords. Try again in ' . ceil($wait / 60) . ' minutes.</p>'
        : '<form method="post" action="' . h(rtrim(REPORTS_BASE, '/') . '/' . $app['slug'] . '/login') . '">'
        . '<input type="hidden" name="next" value="' . h($_SERVER['REQUEST_URI'] ?? '') . '">'
        . '<label for="pw">Password</label>'
        . '<input id="pw" name="password" type="password" autocomplete="current-password" autofocus required>'
        . ($error ? '<p class="error">' . h($error) . '</p>' : '')
        . '<button type="submit" class="primary">Open report</button></form>';
    layout($app['name'] . ' release report', '<main class="narrow"><div class="glass login"><p class="eyebrow">Release report</p>'
        . '<h1>' . h($app['name']) . '</h1>' . $form . '</div></main>', $code);
}

function handle_login(array $app): never
{
    if (lock_remaining($app)) {
        login_page($app, '', 429);
    }
    if (!password_verify((string)($_POST['password'] ?? ''), $app['password_hash'])) {
        record_failure($app);
        usleep(400000);
        login_page($app, 'Wrong password.', 401);
    }
    @unlink(limit_file($app));
    set_login_cookie($app, true);
    $prefix = rtrim(REPORTS_BASE, '/') . '/' . $app['slug'];
    $next = (string)($_POST['next'] ?? '');
    $path = (string)parse_url($next, PHP_URL_PATH);
    $target = str_starts_with($path, $prefix) && !str_ends_with($path, '/login') ? $path : $prefix;
    header('Location: ' . $target, true, 303);
    exit;
}

function copy_button(string $text, string $label = 'Copy'): string
{
    return '<button type="button" class="copy" data-copy="' . h($text) . '">' . h($label) . '</button>';
}

function row(string $label, string $valueHtml, ?string $copy = null): string
{
    return '<div class="row"><div class="label">' . h($label) . '</div><div class="value">' . $valueHtml . '</div>'
        . '<div class="act">' . ($copy !== null && $copy !== '' ? copy_button($copy) : '') . '</div></div>';
}

function file_url(array $app, string $version, string $name): string
{
    return rtrim(REPORTS_BASE, '/') . '/' . $app['slug'] . '/' . rawurlencode($version) . '/file/' . rawurlencode($name);
}

function report_page(array $app, string $version): never
{
    if (!valid_version($version)) {
        not_found();
    }
    $r = read_json(release_dir($app, $version) . '/report.json');
    if (!$r) {
        not_found();
    }
    $dir = release_dir($app, $version) . '/files';
    $files = array_values(array_filter((array)($r['files'] ?? []), fn($f) => is_file($dir . '/' . ($f['name'] ?? ''))));
    $byKind = [];
    foreach ($files as $f) {
        $byKind[$f['kind'] ?? 'other'][] = $f;
    }
    $img = fn(array $f, string $cls) => '<a href="' . h(file_url($app, $version, $f['name'])) . '" target="_blank" rel="noopener">'
        . '<img class="' . $cls . '" src="' . h(file_url($app, $version, $f['name'])) . '" alt="' . h($f['label'] ?? $f['name']) . '" loading="lazy"></a>';

    $l = (array)($r['listing'] ?? []);
    $limits = (array)($r['limits'] ?? []);
    $sa = (array)($r['service_account'] ?? []);
    $track = (string)($r['track'] ?? ($l['release_track'] ?? ''));
    $base = rtrim(REPORTS_BASE, '/') . '/' . $app['slug'];
    $out = '<main class="report">';

    // Top bar: icon, name, version, track, and the download
    $icon = isset($byKind['icon'][0]) ? $img($byKind['icon'][0], 'icon') : '<div class="icon blank"></div>';
    $pills = ($track !== '' ? '<span class="pill track">' . h($track) . '</span>' : '')
        . '<span class="pill">Build ' . h($r['build'] ?? '') . '</span>'
        . '<span class="pill">' . h(gmdate('j M Y, H:i', (int)($r['uploaded'] ?? time()))) . ' UTC</span>';
    $aab = $byKind['aab'][0] ?? null;
    $actions = $aab
        ? '<a class="download" href="' . h(file_url($app, $version, $aab['name'])) . '">&#8615; Download .aab <span>'
            . h(human_size((int)$aab['size'])) . '</span></a>'
        : '<span class="pill">Bundle not stored' . (isset($r['bundle_note']) ? ': ' . h($r['bundle_note']) : '') . '</span>';
    if (!empty($r['github_release_url'])) {
        $actions .= '<a class="ghost" href="' . h($r['github_release_url']) . '" target="_blank" rel="noopener" title="Needs access to the repo">GitHub</a>';
    }
    $actions .= '<a class="ghost" href="' . h($base . '/logout') . '">Sign out</a>';
    $out .= '<header class="glass hero">' . $icon . '<div class="title"><p class="eyebrow">Release report</p><h1>'
        . h($r['app_name'] ?? $app['name']) . ' <span class="ver">' . h($r['version_name'] ?? $version) . '</span></h1>'
        . '<div class="pills">' . $pills . '</div></div><div class="actions">' . $actions . '</div></header>';

    foreach ((array)($r['warnings'] ?? []) as $w) {
        $out .= '<div class="warn glass">&#9888;&#xFE0E; ' . h($w) . '</div>';
    }

    $counter = function (string $key, string $text) use ($limits): string {
        $limit = (int)($limits[$key][1] ?? 0);
        if (!$limit) {
            return '';
        }
        $len = char_len($text);
        return ' <span class="count' . ($len > $limit ? ' bad' : '') . '">' . $len . '/' . $limit . '</span>';
    };

    // ----- Left column
    $left = '';
    $saNote = (string)($sa['note'] ?? '');
    $saClass = ($sa['access'] ?? null) === true ? 'ok' : (($sa['access'] ?? null) === false ? 'bad' : 'muted');
    $left .= '<section class="glass"><h2>App</h2>'
        . row('App name', h($r['app_name'] ?? ''), (string)($r['app_name'] ?? ''))
        . row('Package', '<code>' . h($r['package'] ?? '') . '</code>', (string)($r['package'] ?? ''))
        . row('Version', h($r['version_name'] ?? $version) . ' <span class="muted">(' . h($r['build'] ?? '') . ')</span>',
            (string)($r['version_name'] ?? $version))
        . row('Service account', ($sa['email'] ?? '') !== ''
            ? '<code>' . h($sa['email']) . '</code><div class="note ' . $saClass . '">' . h($saNote) . '</div>'
            : '<span class="muted">' . h($saNote ?: 'not set') . '</span>', (string)($sa['email'] ?? ''))
        . '</section>';

    if ($l) {
        $policy = (string)($l['privacy_policy_url'] ?? '');
        $tags = implode(' ', array_map(fn($t) => '<span class="tag">' . h($t) . '</span>', (array)($l['tags'] ?? [])));
        $left .= '<section class="glass"><h2>Store listing</h2>'
            . row('Title', '<b>' . h($l['app_name'] ?? '') . '</b>' . $counter('app_name', (string)($l['app_name'] ?? '')), (string)($l['app_name'] ?? ''))
            . row('Category', h($l['category'] ?? ''), (string)($l['category'] ?? ''))
            . row('Tags', $tags ?: '<span class="muted">none</span>', implode(', ', (array)($l['tags'] ?? [])))
            . row('Contact email', h($l['contact_email'] ?? ''), (string)($l['contact_email'] ?? ''))
            . row('Privacy policy', $policy !== '' ? '<a href="' . h($policy) . '" target="_blank" rel="noopener">' . h($policy) . '</a>'
                : '<span class="muted">not set</span>', $policy)
            . '</section>';
    }

    $marks = [true => ['&#10003;', 'ok'], false => ['&#10007;', 'bad']];
    $items = '';
    $doneCount = 0;
    $checklist = (array)($r['checklist'] ?? []);
    foreach ($checklist as $c) {
        $done = $c['done'] ?? null;
        $doneCount += $done === true ? 1 : 0;
        [$mark, $cls] = $done === null ? ['&#9675;', 'muted'] : $marks[(bool)$done];
        $items .= '<li><span class="mark ' . $cls . '">' . $mark . '</span><span>' . h($c['text'] ?? '') . '</span></li>';
    }
    if ($items !== '') {
        $left .= '<section class="glass"><h2>Play Console checklist <span class="count">' . $doneCount . '/' . count($checklist)
            . ' done</span></h2><ul class="checklist">' . $items . '</ul></section>';
    }

    $commits = (array)($r['commits'] ?? []);
    $others = array_filter(array_keys(releases($app)), fn($v) => $v !== $version);
    if ($commits || $others) {
        $left .= '<section class="glass">';
        if ($commits) {
            $left .= '<details><summary>' . h($r['changelog_title'] ?? 'Changes') . ' <span class="count">' . count($commits)
                . '</span></summary><ul class="commits">'
                . implode('', array_map(fn($c) => '<li><code>' . h($c) . '</code></li>', $commits)) . '</ul></details>';
        }
        if ($others) {
            $left .= '<div class="others"><span class="muted">Other releases</span> ' . implode('', array_map(
                fn($v) => '<a class="pill link" href="' . h($base . '/' . rawurlencode($v)) . '">' . h($v) . '</a>',
                array_slice($others, 0, 20))) . '</div>';
        }
        $left .= '</section>';
    }

    // ----- Right column
    $right = '';
    if ($l) {
        $right .= '<section class="glass"><h2>Descriptions</h2>';
        foreach (['short_description', 'full_description', 'release_notes'] as $key) {
            $text = (string)($l[$key] ?? '');
            $title = (string)($limits[$key][0] ?? ucfirst(str_replace('_', ' ', $key)));
            $right .= '<div class="block-head"><h3>' . h($title) . $counter($key, $text) . '</h3>'
                . ($text !== '' ? copy_button($text) : '') . '</div>'
                . '<div class="block' . ($key === 'full_description' ? ' scroll' : '') . '">'
                . ($text !== '' ? nl2br(h($text)) : '<span class="muted">empty</span>') . '</div>';
        }
        $right .= '</section>';
    }

    $graphics = '';
    if (isset($byKind['feature'][0])) {
        $graphics .= '<h3>Feature graphic</h3>' . $img($byKind['feature'][0], 'feature');
    }
    foreach (['phone' => 'Phone screenshots', 'foldable' => 'Foldable screenshots'] as $kind => $title) {
        if (!empty($byKind[$kind])) {
            $graphics .= '<h3>' . $title . ' <span class="count">' . count($byKind[$kind]) . '</span></h3><div class="strip">'
                . implode('', array_map(fn($f) => $img($f, 'shot'), $byKind[$kind])) . '</div>';
        }
    }
    if ($graphics !== '') {
        $zip = $base . '/' . rawurlencode($version) . '/graphics.zip';
        $right .= '<section class="glass"><div class="section-head"><h2>Store graphics <span class="count">tap to open full size</span></h2>'
            . '<a class="zip" href="' . h($zip) . '">&#8615; Download all (.zip)</a></div>' . $graphics . '</section>';
    }

    $out .= '<div class="cols"><div class="col">' . $left . '</div><div class="col">' . $right . '</div></div></main>';
    layout(($r['app_name'] ?? $app['name']) . ' ' . $version, $out);
}

/**
 * Every store graphic of a release in one zip: icon, feature graphic,
 * phone/ and foldable/ screenshots. Written by hand (no zip extension
 * needed) with stored entries, since PNGs are already compressed.
 */
function serve_graphics_zip(array $app, string $version): never
{
    if (!valid_version($version)) {
        not_found();
    }
    $r = read_json(release_dir($app, $version) . '/report.json');
    $dir = release_dir($app, $version) . '/files';
    $folders = ['icon' => '', 'feature' => '', 'phone' => 'phone/', 'foldable' => 'foldable/'];
    $entries = [];
    foreach ((array)($r['files'] ?? []) as $f) {
        $kind = (string)($f['kind'] ?? '');
        $name = safe_file_name((string)($f['name'] ?? ''));
        if (!$name || !isset($folders[$kind]) || !is_file("$dir/$name")) {
            continue;
        }
        $short = preg_replace('/^(phone|foldable)-/', '', $name);
        $entries[$folders[$kind] . $short] = "$dir/$name";
    }
    if (!$entries) {
        not_found();
    }

    $t = getdate();
    $dosTime = ($t['hours'] << 11) | ($t['minutes'] << 5) | intdiv($t['seconds'], 2);
    $dosDate = (max($t['year'] - 1980, 0) << 9) | ($t['mon'] << 5) | $t['mday'];
    $parts = [];
    $central = '';
    $offset = 0;
    foreach ($entries as $zipName => $path) {
        $data = (string)file_get_contents($path);
        $crc = crc32($data);
        $size = strlen($data);
        $local = pack('VvvvvvVVVvv', 0x04034b50, 20, 0x0800, 0, $dosTime, $dosDate, $crc, $size, $size, strlen($zipName), 0) . $zipName;
        $central .= pack('VvvvvvvVVVvvvvvVV', 0x02014b50, 20, 20, 0x0800, 0, $dosTime, $dosDate, $crc, $size, $size,
            strlen($zipName), 0, 0, 0, 0, 0, $offset) . $zipName;
        $parts[] = [$local, $path];
        $offset += strlen($local) + $size;
    }
    $end = pack('VvvvvVVv', 0x06054b50, 0, 0, count($entries), count($entries), strlen($central), $offset, 0);

    $download = preg_replace('/[^A-Za-z0-9._+-]+/', '_', ($r['app_name'] ?? $app['name']) . '_' . $version . '_store_graphics') . '.zip';
    header('Content-Type: application/zip');
    header('Content-Length: ' . ($offset + strlen($central) + strlen($end)));
    header('Cache-Control: private, no-store');
    header('Content-Disposition: attachment; filename="' . $download . '"');
    foreach ($parts as [$local, $path]) {
        echo $local;
        readfile($path);
    }
    echo $central, $end;
    exit;
}

function serve_file(array $app, string $version, string $name): never
{
    $name = safe_file_name($name);
    if (!$name || !valid_version($version)) {
        not_found();
    }
    $path = release_dir($app, $version) . '/files/' . $name;
    if (!is_file($path)) {
        not_found();
    }
    $ext = strtolower(pathinfo($name, PATHINFO_EXTENSION));
    $types = ['png' => 'image/png', 'jpg' => 'image/jpeg', 'jpeg' => 'image/jpeg', 'webp' => 'image/webp',
        'aab' => 'application/octet-stream'];
    header('Content-Type: ' . $types[$ext]);
    header('Content-Length: ' . filesize($path));
    header('Cache-Control: private, max-age=3600');
    header('Content-Disposition: ' . ($ext === 'aab' ? 'attachment' : 'inline') . '; filename="' . $name . '"');
    readfile($path);
    exit;
}

function latest_version(array $app): ?string
{
    $v = trim((string)@file_get_contents(app_dir($app['slug']) . '/latest.txt'));
    return $v !== '' ? $v : (array_key_first(releases($app)) ?: null);
}

// --------------------------------------------------------------------------- //
// Styles and script
// --------------------------------------------------------------------------- //

const CSS = <<<'CSS'
:root{color-scheme:dark;--bg:#05060a;--text:#f5f5f7;--muted:rgba(235,235,245,.64);--faint:rgba(235,235,245,.42);
--primary:#0a84ff;--primary-hover:#409cff;--purple:#bf5af2;--pink:#ff375f;--teal:#64d2ff;--ok:#30d158;--bad:#ff453a;--warn:#ffd60a;
--glass:rgba(255,255,255,.06);--glass-2:rgba(255,255,255,.1);--edge:rgba(255,255,255,.12);--edge-2:rgba(255,255,255,.22);
--line:rgba(255,255,255,.08);--highlight:inset 0 1px 0 0 rgba(255,255,255,.14);--shadow:0 20px 50px -12px rgba(0,0,0,.55);
--blur:blur(24px) saturate(180%);--r-sm:12px;--r-md:20px;--r-lg:28px;
--font:-apple-system,BlinkMacSystemFont,"SF Pro Display","SF Pro Text","Outfit","Segoe UI",Roboto,Helvetica,Arial,sans-serif}
*{box-sizing:border-box}main *{overflow-wrap:anywhere}
body{margin:0;min-height:100vh;background:var(--bg);color:var(--text);font:14px/1.5 var(--font);-webkit-font-smoothing:antialiased}
body::before{content:"";position:fixed;inset:0;z-index:-1;pointer-events:none;background:
radial-gradient(circle at 4% 0%,rgba(10,132,255,.55) 0,rgba(10,132,255,0) 34vmax),
radial-gradient(circle at 100% 45%,rgba(191,90,242,.30) 0,rgba(191,90,242,0) 30vmax),
radial-gradient(circle at 40% 105%,rgba(100,210,255,.22) 0,rgba(100,210,255,0) 28vmax),
radial-gradient(ellipse at 50% -10%,rgba(40,60,120,.35) 0,transparent 60%),var(--bg)}
.glass{background:var(--glass);-webkit-backdrop-filter:var(--blur);backdrop-filter:var(--blur);border:1px solid var(--edge);
border-radius:var(--r-md);box-shadow:var(--highlight),var(--shadow)}
.topbar{max-width:1340px;margin:14px auto 0;display:flex;justify-content:space-between;align-items:center;padding:10px 18px;
border-radius:24px;background:rgba(255,255,255,.03);box-shadow:var(--highlight)}
.brand{display:inline-flex;align-items:center;gap:10px;color:var(--text);text-decoration:none;font-weight:700;font-size:16px}
.logo{width:22px;height:22px;border-radius:7px;background:linear-gradient(135deg,var(--primary),var(--purple) 60%,var(--pink))}
.topbar-label{font-size:13px;color:var(--muted)}
@media (max-width:1372px){.topbar{margin:14px 16px 0}}
main.report{max-width:1340px;margin:0 auto;padding:14px 0 32px}main.narrow{max-width:420px;margin:0 auto;padding:12vh 16px 40px}
@media (max-width:1372px){main.report{padding:14px 16px 32px}}
.login{padding:30px;border-radius:var(--r-lg)}
h1{margin:2px 0 0;font-size:28px;font-weight:700;letter-spacing:-.02em;line-height:1.15}
h2{margin:0 0 8px;font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.1em;color:var(--faint)}
h3{margin:12px 0 6px;font-size:13px;font-weight:600}
.eyebrow{margin:0;font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.12em;color:var(--faint)}
.muted{color:var(--muted)}.ok{color:var(--ok)}.bad{color:var(--bad);font-weight:600}
.hero{display:flex;align-items:center;gap:18px;padding:18px 22px;margin-bottom:12px;border-radius:var(--r-lg)}
.hero .icon{width:64px;height:64px;border-radius:16px;display:block;box-shadow:0 10px 30px -8px rgba(10,132,255,.5)}
.icon.blank{background:linear-gradient(135deg,var(--primary),var(--purple) 60%,var(--pink))}
.hero .title{flex:1;min-width:0}
.ver{background:linear-gradient(90deg,var(--primary),var(--purple));-webkit-background-clip:text;background-clip:text;color:transparent;font-weight:700}
.pills{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.pill{display:inline-flex;align-items:center;gap:6px;padding:4px 12px;border-radius:999px;background:var(--glass);border:1px solid var(--edge);
box-shadow:var(--highlight);font-size:12.5px;font-weight:500;color:var(--muted);text-decoration:none}
.pill.link{color:var(--text);margin:2px 4px 2px 0}.pill.link:hover{background:var(--glass-2)}
.pill.track::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 8px var(--ok)}
.actions{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:flex-end}
.download,button.primary{display:inline-flex;gap:8px;align-items:baseline;padding:10px 20px;border-radius:999px;color:#fff;text-decoration:none;
font-weight:600;font-size:14px;background:var(--primary);border:1px solid transparent;
box-shadow:0 8px 24px -6px rgba(10,132,255,.6),inset 0 1px 0 0 rgba(255,255,255,.25);transition:background .2s}
.download:hover,button.primary:hover{background:var(--primary-hover)}
.download span{font-weight:400;opacity:.8;font-size:12px}
.ghost,.zip{padding:9px 16px;border-radius:999px;background:var(--glass);border:1px solid var(--edge);box-shadow:var(--highlight);
color:var(--text);text-decoration:none;font-size:13.5px;font-weight:600;transition:background .2s}
.ghost:hover,.zip:hover{background:var(--glass-2)}
.warn{padding:10px 16px;margin:0 0 10px;border-radius:var(--r-sm);color:var(--warn);background:rgba(255,214,10,.08);border-color:rgba(255,214,10,.25);font-size:13px}
.cols{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;align-items:start}
.col{display:flex;flex-direction:column;gap:12px;min-width:0}
section{padding:14px 18px}
.section-head{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px}.section-head h2{margin:0}
.zip{flex:none;padding:5px 13px;font-size:12px;white-space:nowrap;color:var(--primary-hover)}
.row{display:grid;grid-template-columns:120px minmax(0,1fr) auto;gap:10px;align-items:center;padding:7px 0;border-top:1px solid var(--line)}
section h2+.row{border-top:0}.label{color:var(--muted);font-size:13px}
code{font:12.5px/1.4 "SF Mono",ui-monospace,Menlo,Consolas,monospace}.note{font-size:12px;margin-top:2px}
button.copy{border:1px solid var(--edge);background:var(--glass);box-shadow:var(--highlight);color:var(--primary-hover);border-radius:999px;
padding:3px 12px;font:600 12px/1.5 var(--font);cursor:pointer;white-space:nowrap;transition:background .2s,transform .1s}
button.copy:hover{background:var(--glass-2)}button.copy:active{transform:scale(.95)}
button.copy.done{background:var(--ok);border-color:var(--ok);color:#04130a}
.block-head{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:12px}.block-head h3{margin:0}
section h2+.block-head{margin-top:2px}
.block{margin-top:6px;padding:10px 13px;border-radius:var(--r-sm);background:rgba(255,255,255,.035);border:1px solid var(--line);font-size:13.5px;color:rgba(245,245,247,.92)}
.block.scroll{max-height:230px;overflow:auto}
.count{font-weight:500;font-size:11.5px;color:var(--faint);text-transform:none;letter-spacing:0}.count.bad{color:var(--bad)}
.tag{display:inline-block;padding:1px 10px;margin:1px 3px 1px 0;border-radius:999px;background:rgba(10,132,255,.16);color:var(--primary-hover);font-size:12px;font-weight:500}
a{color:var(--primary-hover)}
.feature{width:100%;max-height:140px;object-fit:cover;border-radius:var(--r-sm);display:block;border:1px solid var(--edge)}
.strip{display:flex;gap:10px;overflow-x:auto;padding-bottom:4px;scroll-snap-type:x mandatory}
.strip a{flex:none;scroll-snap-align:start}.shot{height:190px;width:auto;border-radius:var(--r-sm);display:block;border:1px solid var(--edge)}
.checklist{list-style:none;padding:0;margin:0;font-size:13px}
.checklist li{display:flex;gap:8px;padding:3px 0;color:rgba(245,245,247,.9)}.mark{flex:none;width:16px;font-weight:700;text-align:center}
details summary{cursor:pointer;font-weight:600;font-size:13px}
.commits{padding-left:18px;margin:8px 0 0;font-size:12.5px;color:var(--muted)}.others{margin-top:8px;font-size:13px}
details+.others{border-top:1px solid var(--line);padding-top:8px}
form label{display:block;margin:20px 0 8px;color:var(--muted);font-size:13px}
input[type=password]{width:100%;padding:13px 16px;font:16px var(--font);border-radius:14px;border:1px solid var(--edge);background:rgba(255,255,255,.05);color:var(--text);outline:none;box-shadow:var(--highlight)}
input[type=password]:focus{border-color:var(--primary);box-shadow:0 0 0 3px rgba(10,132,255,.3)}
button.primary{margin-top:16px;width:100%;justify-content:center;padding:13px;font-size:15px;cursor:pointer}
.error{color:var(--bad)}
::-webkit-scrollbar{width:10px;height:10px}::-webkit-scrollbar-thumb{background:rgba(255,255,255,.14);border-radius:10px}::-webkit-scrollbar-track{background:transparent}
@media (max-width:900px){.cols{grid-template-columns:minmax(0,1fr)}.hero{flex-wrap:wrap}.actions{width:100%;justify-content:flex-start}}
@media (max-width:520px){main.report{padding:10px 10px 24px}.topbar{margin:10px 10px 0;padding:9px 14px}.topbar-label{display:none}
.row{grid-template-columns:84px minmax(0,1fr) auto;gap:8px}.label{font-size:12px}
.hero{padding:16px}.hero .icon{width:54px;height:54px}h1{font-size:23px}.shot{height:170px}}
CSS;

const JS = <<<'JS'
document.addEventListener('click', async (e) => {
  const b = e.target.closest('button.copy');
  if (!b) return;
  const text = b.getAttribute('data-copy');
  try {
    await navigator.clipboard.writeText(text);
  } catch (err) {
    const t = document.createElement('textarea');
    t.value = text; t.style.position = 'fixed'; t.style.opacity = '0';
    document.body.appendChild(t); t.select(); document.execCommand('copy'); t.remove();
  }
  const old = b.textContent;
  b.textContent = 'Copied'; b.classList.add('done');
  setTimeout(() => { b.textContent = old; b.classList.remove('done'); }, 1500);
});
JS;

// --------------------------------------------------------------------------- //
// Router
// --------------------------------------------------------------------------- //

header('X-Robots-Tag: noindex, nofollow');
header('Referrer-Policy: no-referrer');
header('X-Content-Type-Options: nosniff');
header('X-Frame-Options: DENY');

$path = (string)(parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH) ?: '/');
$base = rtrim(REPORTS_BASE, '/');
if ($base !== '' && str_starts_with($path, $base)) {
    $path = substr($path, strlen($base));
}
$seg = array_values(array_map('rawurldecode', array_filter(explode('/', $path), 'strlen')));
$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';

if (!$seg || $seg === ['index.php']) {
    not_found();
}
if ($seg[0] === 'api') {
    api($seg[1] ?? '', $method);
}
$app = load_app($seg[0]);
if (!$app) {
    not_found();
}
$rest = array_slice($seg, 1);
if ($rest === ['login'] && $method === 'POST') {
    handle_login($app);
}
if ($rest === ['logout']) {
    set_login_cookie($app, false);
    header('Location: ' . $base . '/' . $app['slug'], true, 303);
    exit;
}
if (!logged_in($app)) {
    login_page($app, '');
}
if (!$rest) {
    $latest = latest_version($app);
    $latest ? report_page($app, $latest) : layout($app['name'], '<main class="narrow"><div class="glass login"><h1>' . h($app['name'])
        . '</h1><p class="muted">No release has been published yet.</p></div></main>');
}
if (count($rest) === 1) {
    report_page($app, $rest[0]);
}
if (count($rest) === 2 && $rest[1] === 'graphics.zip') {
    serve_graphics_zip($app, $rest[0]);
}
if (count($rest) === 3 && $rest[1] === 'file') {
    serve_file($app, $rest[0], $rest[2]);
}
not_found();
