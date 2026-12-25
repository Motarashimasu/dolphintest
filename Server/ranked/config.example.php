<?php
// Ranked server settings. Copy this file to config.php (same folder) and fill it in.
// config.php stays on your hosting: never share its contents (it holds passwords).
return [
    // MySQL / MariaDB (cPanel > MySQL Databases). On cPanel the host is almost always localhost.
    'db_host' => 'localhost',
    'db_name' => 'tecshideout_sparking',
    'db_user' => 'tecshideout_nottec2',
    'db_pass' => 'PUT-YOUR-DB-PASSWORD-HERE',

    // Discord login (Discord Developer Portal > your app > OAuth2).
    'discord_client_id' => '1431360832750620702',
    'discord_client_secret' => 'PUT-YOUR-DISCORD-CLIENT-SECRET-HERE',
    // Must match a Redirect added under OAuth2 > Redirects, exactly.
    'discord_redirect' => 'https://tecshideout.ct.ws/sparking/discord.php',

    // Password for admin.php (12+ characters). Leave empty to turn the admin panel off.
    'admin_key' => '',

    // Shared replays (replays.php), all optional: where the files go (keep it out of reach of
    // browsers; an .htaccess is written there), the total size kept (the oldest go first) and
    // how many replays one player may share per day.
    // 'replay_dir' => __DIR__ . '/replay_files',
    // 'replay_max_mb' => 1500,
    // 'replay_daily' => 30,

    // Profile pictures (account.php > picture): where they're kept, and this server's public
    // address for their links (normally worked out from the request).
    // 'pic_dir' => __DIR__ . '/pics',
    // 'public_url' => 'https://tecshideout.ct.ws/sparking/',

    // Automatic updates (update.php; Docs/UPDATES.md). Cloudflare R2: your account ID, the
    // bucket, and an R2 API token that can only READ that bucket (R2 > Manage API tokens >
    // "Object Read only", this bucket only). This server only signs short-lived download links
    // with it; it never uploads. Leave them empty to keep updates off.
    // 'r2_account_id' => '',
    // 'r2_access_key' => '',
    // 'r2_secret_key' => '',
    // 'r2_bucket' => '',
    // 'update_prefix' => '',      // a folder inside the bucket, if the release script uses one

    // The website's four download buttons (index.php; download.php counts the clicks, see
    // admin.php > Support). Each one is a link ("url") or a file in the R2 bucket above ("r2":
    // its name in the bucket; every click gets a link that works for 10 minutes). One with
    // neither shows "Coming soon". "version" and "size" are only shown under the name.
    // 'downloads' => [
    //     ['label' => 'Windows', 'note' => 'Installer for Windows 10 / 11', 'version' => '212', 'size' => '420 MB',
    //      'url' => 'https://example.com/SparkingSetup.exe'],
    //     ['label' => 'Linux', 'note' => 'For Linux and Steam Deck', 'r2' => 'installers/Sparking-linux.tar.gz'],
    //     ['label' => 'Portable', 'note' => 'Windows, no install (zip)'],
    //     ['label' => 'Mac', 'note' => 'For macOS 11 or newer (Apple Silicon and Intel)',
    //      'r2' => 'installers/Sparking-macos.zip'],
    // ],

    // The Cloudflare mirror (Server/cloudflare-worker): the same long random password as the
    // worker's PROXY_KEY secret (16+ characters). Then the server sees mirror players' own
    // addresses (login limits) and hands out links to the mirror. Never share it.
    // 'proxy_key' => '',
];
