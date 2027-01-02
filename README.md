# Forever Flip Sync

[GNU GPL version 3 only](LICENSE) · [Earlier MIT and third-party terms](THIRD_PARTY_NOTICES.md)

## Forever Flip 0x39 + Sync 0xAG

The [addon](https://github.com/ErorNya/ForeverFlip) and its helper share version `3.9.0`. The
release has the helper for Windows and for [Linux](#linux).
The public download gets **up to seven days of site prices** without an
account. Only GitHub scan sharing needs a sign-in. There is no site sign-in, private journal or
listing upload, plan download or 30-day site feed in the public app.

The stable release is [Forever Flip 0x39 + Sync 0xAG](https://github.com/ErorNya/ForeverFlip/releases/tag/v3.9.0).
The addon repository keeps the [release verification record](https://github.com/ErorNya/ForeverFlip/blob/main/docs/release-3.9.0.md).

**Sync 0xAG for 3.9.0 is unsigned.** Windows cannot verify the publisher. Download it from
the [addon releases](https://github.com/ErorNya/ForeverFlip/releases). Before starting Sync,
run `Get-FileHash .\ForeverFlipSync.exe -Algorithm SHA256` in PowerShell, or
`sha256sum ForeverFlipSync-linux-x86_64` on Linux, and compare the result with the SHA-256
beside the file on GitHub.

1. Exit WoW and quit Sync from the tray. Back up your addon, SavedVariables and Sync profile.
2. Update Sync first. Use the same [release](https://github.com/ErorNya/ForeverFlip/releases)
   for both files. Leave **Beta versions** off for stable updates.
3. Check **Game** and install the addon. Start WoW again and check `/ff diag` for `3.9.0`.
4. Log in with your character and use `/reload`. In Sync, click **Auction prices → Get 7 day
   prices [Beta]**. Restart WoW when Sync first creates `ForeverFlip_Official`. Use `/reload`
   for later price updates. The Beta label applies to the price button.

## Public downloads and sharing

- **GitHub uploads.** Under **Data sources → GitHub**, choose **Sign in** to enable
  **Share my full scans publicly**. After a full scan, press **Send my scan to the community** in the addon's
  settings and agree to the reload. Sync picks the scan up by itself. It is checked (complete, at most 7 days old, seal
  intact) and shared through a secret gist and an issue in the
  [data repository](https://github.com/ErorNya/ForeverFlip-Data).
- **Farm data.** Off until you turn on **Share farm data publicly** and agree to what it lists. Sync then opens an issue in the data repository, at most
  every 15 minutes and 40 times a day, with merchant stock and, after a week ends, new ore and herb locations and minutes spent by zone and hour of a UTC day. Your GitHub name is public on each
  issue. Merchant stock names your realm and faction, the merchant and the hour you saw it, so anyone can see where the account behind that name plays and when it was there.
  What does not fit into one upload goes with the next. An upload refused because your GitHub account is younger than 7 days or has sent too much that day goes out again a day later.
  The upload leaves out your character, gold, bags and individual runs. The aggregator uses a hash of the GitHub name in its registry. Everyone can download `farm.txt`.
  A place needs two players before it can enter a loop.
- **Also share weekly yields publicly** starts off. If you already share Farm data, turn that switch off and back on to see the choice.
  Sync can then include completed UTC weeks saved here. Each line gives the map, goal, number of runs, seconds on site, stops, successful stops and counts of target items.
  A goal needs two runs and ten minutes in one zone in one week. Fishing and skinning stay local. Turning off Farm sharing clears this choice.
  Issues already sent remain public. No sign-in or sharing is needed to receive the estimates.
  The aggregator uses the latest eligible week per GitHub account, up to eight weeks old. A rate needs three accounts in the same market, zone and goal.
  Stop statistics need at least 30 stops each from three accounts. WoW Forever and every Retail region have separate rates.
  The `R` line extends FFM1. Older readers ignore it. Update the aggregator before distributing the sending version of Sync.
- **GitHub downloads.** Sync writes community scan summaries for your realms into the
  `ForeverFlip_Shared` addon. No GitHub account is needed to download them.
- **7-day prices.** In the public build, choose **Get 7 day prices [Beta]** under **Auction prices**.
  No sign-in is needed. **Get 7-day prices automatically** is on by default and works independently
  of **Sync automatically**. The bottom bar shows the current step. When the server supplies the
  download size, the percentage refers to the current auction house. **Price download** shows the
  saved price count, number of auction houses and newest snapshot, or the latest error. Sync keeps
  this result when you close the app. A site that supports the new check can confirm an unchanged
  price pack without sending its contents again. Older sites still send the whole pack.
  The button, automatic checks and `ForeverFlipSync.exe --site-prices` all use `/api/sync/free`.
  The snapshot's UTC date counts as one of the seven dates. A pack with older days or hourly records
  fails validation before any file is replaced. Local history can span more than seven days.
- **Retail prices.** With a `_retail_` game chosen, the same button gets the prices of the region's stackable goods
  and of the other items of your realms, for the six realms you played on last. Requests carry `product=retail`, the
  region of the client and the realm's name, which Sync reads from Forever Flip's save. The site starts to collect a realm
  when it is first asked for and stops seven days after the last request. Until then its pack holds only the goods.
  Past prices of stackable goods from before the site's first own day come from
  [AzerothAuctions](https://azerothauctions.com) and are marked, because they say nothing about sales.
- **Choosing markets.** On WoW Forever, both automatic and manual downloads check the character folders under
  `_forever_/WTF/Account/<account>` against that account's Forever Flip saves. Log in with the addon
  and use `/reload` to save a new character's region, mode and faction. Older saves can supply these
  from auctions. Numeric directory names alone cannot determine a mode. Price requests include
  the region and house ID and omit account IDs and character names. Sync includes the neutral
  house of each detected region and mode even before the character visits it. It reuses the
  neutral prices from either faction's pack and requests missing or stale prices separately.
  The next automatic check also detects changes to character folders without uploading an
  unchanged scan again. With no identified market, Sync leaves installed data alone.
- **GitHub updates.** Sync looks for new addon and Sync releases when it starts and every six hours;
  **Check now** does it at once. **Auto-update addon** applies only to the addon. Choose
  **Download** next to **Sync app** to update the helper, or switch on **Auto-update Sync** under
  Settings: Sync then downloads its new version, checks it and restarts by itself. **Beta versions**
  includes pre-releases.

## Maintainer build only

The following account features require the separate `full` build. Choosing **Full installation**
in the public app only changes where it keeps files.

- **Linked site prices.** In the account-enabled build, link the website under **Data sources** and choose **Get site prices**
  for an immediate download. **Get site prices automatically** is on by default and checks hourly when
  automatic sync is paused. Automatic sync also brings the latest site prices during its passes. Linked
  accounts can also run `ForeverFlipSync.exe --site-prices`. Sync downloads the official website pack
  for each detected market,
  validates its size, scope, timestamp and digest, merges neutral data separately and writes
  `ForeverFlip_Official` atomically. Restart WoW after the first installation, then use `/reload`
  for later updates. **Auction prices** shows the website's price count and snapshot time alongside
  GitHub community scans for each auction house. Each listed item can have up to 30 daily and 24 hourly prices. Missing observations
  stay empty. The addon uses the daily sales rate and observation hours to estimate `Sale chance`
  for the whole lot at its price and listing duration. Sync requests the older format only for
  Forever Flip 0x38. The addon checks live listings before it permits a trade.
  During a first cold 30-day pack build, the window reports the auction
  house being downloaded and when the site is preparing its pack. Repeated polls reuse the server's
  cached pack metadata instead of reopening the price database.
- **Linked site account.** Use **Sign in** under **Data sources → Website** to link the helper.
  Linked accounts receive plans and official price packs and upload their private
  journal. Overlapping packs keep the latest scan and its
  matching hourly sales for each house, including the neutral house.
  Journal entries use their recorded auction house. A missing house can be inferred only when
  the character's saved journal names one supported house and no others. Ambiguous mail and
  entries from unsupported realms stay local. Identical sales in one second receive separate
  occurrence numbers within their market, so retries preserve the weekly totals. After upgrading,
  Sync replays each previously synced file once to recover duplicates still in the addon's last
  500 entries per character. Older history and previously inferred houses cannot be reconstructed.
  Linking a different account or site sends it the available journal and, if enabled there, the
  current listings. Renewing a token for the same account preserves the upload checkpoints.
  Sync records a local fingerprint of the destination in its state file.
  A GitHub outage leaves site downloads and private uploads available. Signing out clears
  site plans in every configured installation that Sync can reach. Use `/reload` afterwards.
  If Sync cannot reach the site during sign-out, revoke the device on the site when back online.
- **Optional listing alerts.** Enable tracking in the site's profile. After logout or `/reload`,
  Sync reads the saved buyouts and posts a separate snapshot per character and house to
  `/api/sync/listings`. The site receives a pseudonymous character number, house, revision, time,
  completeness flag, auction IDs, numeric variants, unit prices, quantities and expiry times.
  A complete empty snapshot clears the house for that character. An incomplete one updates observed
  rows and explicitly removes confirmed cancelled or sold IDs. Unseen rows stay until expiry or a full refresh.
  Sync retries unacknowledged snapshots independently of the journal. Turning tracking off
  removes active rows on the site. Re-enabling it refreshes saved listings once, even if Sync was
  offline for both changes and the game file is unchanged. Private listings, character names, Auctionator prices and
  TSM data never enter the community repository.

## Using Sync

Select your installation under **Game** and choose **Sync now** to refresh community scans.
**Settings** controls automatic sync, automatic site prices and closing to the tray.
**Start in tray with Windows** is available outside Portable mode.
Sync now uses the current light or dark design. Older saved Classic appearance values are
ignored, so they cannot bring back the removed layout.

If a saved installation moves, the game picker offers detected clients of the same type.
Choose the new folder before syncing. Sync never switches from Forever to Retail on its own.
An explicit command-line or environment path takes priority and is never replaced automatically.

Players download `ForeverFlipSync.exe`, or `ForeverFlipSync-linux-x86_64` on Linux, from the
[Forever Flip releases](https://github.com/ErorNya/ForeverFlip/releases). Sync and the addon share a
version number: the addon's release tags both repositories, and the addon's release workflow builds both
files from this repository at the same tag.

### Installing Sync

You can run the downloaded EXE directly. It keeps its profile in `%APPDATA%\ForeverFlipSync`.
Run `ForeverFlipSync.exe --setup` or choose **Settings → Install Sync…** in the packaged app.
Select a mode, choose a writable destination with **Browse…**, then choose **Install**.
Quit any running copy from the tray before opening `ForeverFlipSync.exe` in the selected folder.

- **Portable** keeps settings and sync state in the `data` folder next to the executable. It creates
  no shortcut or Windows startup entry. Move the entire folder together. Encrypted sign-ins are
  tied to the Windows user and may require signing in again on another PC.
- **Full installation** uses `%APPDATA%\ForeverFlipSync` for settings. It adds a Start menu shortcut
  when available and writes `Uninstall-ForeverFlipSync.ps1` in the selected folder. Run that script
  in PowerShell to remove the app. It keeps settings and unrelated files.

Both modes install the same edition. Switching modes leaves the previous settings in their original
folder. To open setup offline, run `.\ForeverFlipSync.exe --setup`. To install from a terminal,
use a destination separate from the running executable's folder.

```powershell
.\ForeverFlipSync.exe --install portable --destination D:\Apps\ForeverFlipSync
.\ForeverFlipSync.exe --install full --destination "$env:LOCALAPPDATA\Programs\ForeverFlipSync"
```

The installer recognises an existing copy by `ForeverFlipSync.portable.json` or
`ForeverFlipSync.install.json`. It stages the new executable before replacing the old one.

### Linux

`ForeverFlipSync-linux-x86_64` is one file that needs no Python. It runs on 64-bit distributions with
glibc 2.35 or newer, such as Ubuntu 22.04, Debian 12, Fedora 36 and later ones. Its window needs X11
or XWayland. Allow it to run in its properties or in a terminal, then start it:

```sh
chmod +x ForeverFlipSync-linux-x86_64
./ForeverFlipSync-linux-x86_64
```

- **Install Sync…** under **Settings** copies it to `~/.local/share/ForeverFlipSync` and adds Forever Flip
  Sync to the application menu. `--install full` does the same from a terminal. Quit the first copy from
  the tray and start the installed one. Settings are in `~/.config/ForeverFlipSync` either way.
- **The game** is looked for in the prefixes of Wine, Lutris, Faugus, Bottles, Heroic and Steam and on
  mounted local disks. When Sync finds several copies, choose yours under **Game**.
- **Updates** work as on Windows: **Download** next to **Sync app**, or **Auto-update Sync** under
  Settings. Sync compares the SHA-256 with GitHub's, tries whether the new file starts, puts it in place
  and restarts. If the new version stops twice within its first minute, the previous one comes back.
- **Keep in tray on close** and **Start in tray at login** need a desktop that shows tray icons: KDE
  Plasma, Xfce, Cinnamon, or GNOME with the AppIndicator extension.
- **To remove it**, quit Sync from the tray and choose **Uninstall** in the right-click menu of its menu
  entry, or run `~/.local/share/ForeverFlipSync/ForeverFlipSync --uninstall`. Your settings stay.

### Backups and removal

The profile holds settings, saved sign-ins and sync state. Quit from the tray before copying it.
Sync keeps two addon backup ZIPs per game in `addon-backups` for the first installation and
`profiles/<id>/addon-backups` for additional ones. Back up the game's `WTF` folder separately.

To remove Sync, disable **Start in tray with Windows** if available, sign out of GitHub if
connected and select **Quit** in the tray. For Full installation, run the supplied uninstaller.
For a standalone or portable copy, remove the EXE. Save any profile or backup files you need
before removing them. The game addon and SavedVariables are separate.

### One-time downloads

Quit the running copy first. In PowerShell, run one command from the folder containing the EXE.
These commands leave your saved sharing preference unchanged.

| Command | Result |
|---|---|
| `.\ForeverFlipSync.exe --site-prices` | Request up to seven days of site prices for detected Forever markets in public Sync. |
| `.\ForeverFlipSync.exe --once --download-only` | Run one sync pass without uploads. |

`--site-prices`, `--download-only` and `--upload` cannot be combined. See the
[command-line reference](https://github.com/ErorNya/ForeverFlip/blob/main/docs/community.md#command-line-options)
for game paths, updates and diagnostics.

### Upgrading to Forever Flip

Exit the previous helper before starting Forever Flip Sync. Outside Portable mode, the first run moves your previous
profile into `%APPDATA%\ForeverFlipSync`. Existing settings in that folder take precedence.
Conflicting previous files are kept in a local `previous-profile-*`
folder under the new profile. Both generations of encrypted sign-ins and site price packs work.
The packaged helper also updates your existing Windows startup entry if you enabled it.

Install the `ForeverFlip-<version>.zip` for the same release through Sync or unpack its
`ForeverFlip` folder into `Interface\AddOns` with the game closed. When upgrading by hand, back up
the old `ForeverFlip` folder and SavedVariables first, then replace the folder. Sync installs only a
zip that holds one `ForeverFlip` folder whose TOC carries the expected version and lists only files
that are present.
The repositories are `ErorNya/ForeverFlip`, `ErorNya/ForeverFlipSync` and `ErorNya/ForeverFlip-Data`
since 17 December 2026; GitHub forwards the old repository addresses, so released helpers keep
working. The site address is unchanged.

## Files

| File | Role |
|---|---|
| `foreverflip_sync.py` | Transfer engine, retry state and the command-line entry point |
| `site_link.py` | Device linking, official packs, plans, journal and private listing snapshots |
| `sync_gui.py`, `smooth.py`, `tray.py` | The window, its drawing, the tray icon |
| `season.py` | The window's look from 25 December to 4 January |
| `ffscan.py` | Formats: SavedVariables reader, FFR1 full scans, the seal, the checks, FF1 summaries, `Data.lua` |
| `game_location.py` | Finding and checking the WoW Forever installation |
| `addon_update.py`, `self_update.py` | Addon updates from GitHub releases; updating the helper itself |
| `github_login.py` | GitHub device-flow sign-in, token kept encrypted for the Windows user |
| `sync_log.py` | The log file `logs/sync.log`, what is taken out of it, and the hooks for errors nobody caught |
| `diagnostics.py` | The zip for a bug report and the link to the filled-in form |
| `farm_data.py` | Farm data: reading it from the addon's save, the upload, its checks, and the shared `farm.txt` |
| `retail_prices.py` | Site prices for a Retail client: which realms, the download, what is installed |
| `saves_backup.py` | Daily copies of `ForeverFlip.lua`, off until switched on |
| `schema.py` | Numbered upgrades of the settings and state files |
| `profiles.py`, `autostart.py`, `single_instance.py` | Several game copies, start at login, one running copy |
| `self_update.py`, `installer.py` | Sync's own updates with the way back, the installer and uninstaller |
| `linux_desktop.py`, `sni_tray.py` | Linux: menu entry and icon, scale, light or dark theme, tray icon |
| `aggregate.py` | The aggregator, run by the data repository's workflow |
| `assets/` | The design system "Quiet Terminal 2.0", `theme/` tokens, `icons/` SVG, `app/` and `tray/` icons, `textures/`, `winter/` and `app-icon.ico` |
| `tools/build_sync_helper.py` | Builds the packaged Sync for the system it runs on with PyInstaller and self-tests it |
| `tools/sign_sync_helper.py` | Signs a copy or verifies a remotely signed release on Windows |

## Development

The tests run the addon's own Lua (through lupa) to check that what Python writes the addon reads, so
they need the addon checkout. Clone it beside this repository as `..\addon`, or set `FF_ADDON` to its
folder.

Sync is developed on Windows and Linux from the same checkout, even the same folder on a shared
disk. `.gitattributes` keeps every text file LF on both systems, so neither sees the other's files
as changed. The same commands work in PowerShell and Bash:

```sh
python -m pip install -r requirements-dev.txt
python tools/check.py            # pyflakes, then every test
python tools/check.py pipeline   # pyflakes, then tests/test_*pipeline*.py
python tools/check.py --tests    # the tests without pyflakes
```

Four test files run at once, each in a process of its own. `FF_JOBS=1` runs them one after another.

`git config core.hooksPath .githooks` runs `tools/check.py` before each commit on both systems. The
hook uses `FF_SYNC_PYTHON` when set, then the workspace's `..\.tools\python\Scripts\python.exe`, then
`python3` or `python`, whichever has lupa and pyflakes. On Linux the tests that need Tk run under
a desktop session or `xvfb-run -a`, as CI does. A few tests need Windows or PyInstaller and are skipped
elsewhere: CI runs them on both systems before a release.

Running from source defaults to the maintainer build. Set `FF_SYNC_EDITION=public` to test the
player edition from source. The packaged app reads its bundled edition even if this variable is set.
Run `python foreverflip_sync.py` for the window; on Linux add `--gui`, because without it the app
keeps syncing in the console there. The packaged file opens its window on both. On Linux the tray icon is a
StatusNotifierItem over D-Bus (`sni_tray.py`, through jeepney) and the start at login is
`~/.config/autostart/forever-flip-sync.desktop`. A run from the sources never replaces itself: the window
links to the release instead. The Python that uv downloads has a Tk without Xft, so its window shows X11's
bitmap font; the distribution's Python and the packaged file show the desktop's fonts.
`python foreverflip_sync.py --self-test` checks the window and TLS offline on either system. Use `--once` for one pass or `--console --upload`
for continuous sharing. For a single pass without uploading scans, private journal entries or listings,
run `python foreverflip_sync.py --once --download-only`. A linked account still receives prices
and plans. The flag applies only to this run and preserves the saved sharing preference.
Turning off community scan sharing alone still allows a linked account to sync its journal
and any opted-in listings. A one-off pass returns a nonzero exit code when either exchange
fails. Sync keeps any successful downloads so the next pass can resume.

For a paired CI run, dispatch the Sync CI workflow on the candidate branch with the
`addon_ref` input set to the matching addon commit SHA. Leaving it blank tests against
the default addon branch. CI builds a test executable without signing or publishing it.

Build the two editions into separate folders. The `full` build is the maintainer's
private Sync with the linked-site account features. The `public` build is the player download and
the only one that the release workflow publishes. Signing is required for future stable releases,
while `v3.6.0` to `v3.9.0` were each approved unsigned as a documented exception. The full build does
not replace itself with the public release.

```powershell
python -m pip install -r requirements-helper.txt
# Your local Sync
python tools/build_sync_helper.py --edition full --output dist/full

# The release Sync
python tools/build_sync_helper.py --edition public --output dist
```

The same commands on Linux build `ForeverFlipSync-linux-x86_64`. Use the distribution's Python with its Tk
(`python3-tkinter` or `python3-tk`). That file runs only where glibc is as new as on the computer that
built it, so the release is built on Ubuntu 22.04. CI keeps its Linux file for seven days to try before a release.

Omitting `--output` keeps the same separation: `public` goes to `dist`, while `full` goes to
`dist/full`. The build checks the Windows version resource, bundled licenses and offline self-test.
The release check requires `edition=public`, `site_history_days=7` and `site_account=false` in
the packaged app's `--self-test --self-test-report runtime.json` output.
In Windows Explorer, open Properties and select Details to see the release version
and Sync name under Product version. A beta also carries the Windows prerelease flag.

Sync reads `FF_GITHUB_TOKEN`, `FF_GAME`, `FF_SITE` and `FF_SYNC_THEME` (`dark` or `light`) from the
environment. In the maintainer build, `FF_WEBSITE_CONTROLS=0` hides the site account controls.
The public app always keeps them off.

Do not tag or release from here: `python tools/devflow.py release` in the addon writes the version into
`foreverflip_sync.py`, commits and tags both repositories, and pushes this one first.

## License and source

The original code in this version uses [GPL version 3 only](LICENSE).
Redistributors must preserve notices and provide the corresponding source under the GPL.
Clearly identify modifications and their dates. Submit code only when you can license it on
these terms. Third-party components retain the permissions described in
[the notices](THIRD_PARTY_NOTICES.md). No trademark license or endorsement is implied.

The packaged programs include dependency licenses. To read them, choose a new directory
under an existing writable parent. No account, game installation or network is needed.

```powershell
.\ForeverFlipSync.exe --export-licenses .\Sync-Licenses
```

Source checkouts export the project notices and the checked-in license texts.
The packaged program also includes the terms from the exact installed dependencies.
For a release, use the matching source archive and the instructions above to rebuild.
The GPL for code does not change rights to community scans, private journals or game data.

## Windows signing

The build script creates an unsigned local test build. For a public Windows signature you need
the Windows SDK with SignTool and a trusted code signing certificate with a private key in
the Windows personal certificate store. The signing tool uses the selected certificate in
place. Keep the key with its provider or hardware token.

From the Sync checkout, set `$thumbprint` to the 40 hexadecimal digits of your certificate
and run the following command on the release build before copying it to any other location.

```powershell
python tools/sign_sync_helper.py --exe dist/ForeverFlipSync.exe --thumbprint $thumbprint
```

The default store is `CurrentUser\My`. Use `--store LocalMachine` for `LocalMachine\My`.
The thumbprint selects the certificate. SignTool uses SHA-256 for the file and timestamp.
The default DigiCert RFC 3161 endpoint receives a digest over HTTP and returns a signed
timestamp. To use your signing provider's HTTPS endpoint, pass `--timestamp-url` with that URL.
Signing takes place on a temporary copy. Verification and the offline runtime test must both
succeed before the new file replaces the original.

For a build signed by a remote service, verify the result on Windows before uploading it.

```powershell
python tools/sign_sync_helper.py --exe dist/ForeverFlipSync.exe --verify-only
```

This checks Windows trust, an embedded SHA-256 signature, an RFC 3161 timestamp and the
frozen helper runtime, then prints the SHA-256 of the final file. Use `--thumbprint` to
require a particular signer when its certificate is fixed. With rotating certificates,
restrict the signing service to the intended publisher profile. On failure, stop the release.
Copy the verified bytes for the legacy helper filename and regenerate any local checksums.
