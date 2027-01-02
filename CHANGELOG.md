# Changelog

## [Unreleased]

**In the beta Forever Flip 0x40b2 + Sync 0xAHb2**, which is unsigned. 0xAHb brought the Retail prices, and the Farm data and the prices by hour are new in this one.

### Added

- **Farm data can be shared, if you want to.** Turn on **Share farm data publicly**. Sync then sends what merchants had left while you play, and once a week the new places of ore and herbs
  you found and how long you farmed in each zone by hour. The upload is public on GitHub and carries your GitHub name. What a merchant had left goes with your realm, your faction and the
  hour, so others can see where you play; Sync says so and asks first. Your character, gold and bags are never sent. Everyone gets the result with the community prices: a place counts once two
  players have found it.
- **Weekly Farm yields have a separate switch.** Leave it off to keep your totals on this computer. Turning it on shares completed weeks publicly under your GitHub name.
  Farm can use the median from three players in WoW Forever or in your Retail region even if you share nothing.
- **The prices button works on WoW Retail.** Choose your `_retail_` folder under Game and press it: Sync gets seven days of prices of your region's
  stackable goods and of the gear, pets and other items of your realms, up to the six you played on last. The site begins to collect a
  realm when somebody asks for it, so the first time the goods come at once and the rest within about two hours. Sync says so.
  Past prices of stackable goods from before the site's own first day come from [AzerothAuctions](https://azerothauctions.com).
- **The free prices say at which hours an item is cheap and dear, on WoW Forever.** The addon shows them in the tooltip and on Buy. Only items whose price follows the
  hour have them. They describe the last two weeks: a pair of hours that had worked on 7 of 8 days worked 51 to 58% of the time afterwards. An older
  Sync keeps getting the prices without them.

### Fixed

- **Community and site prices load on the current Retail client.** Sync's price addons named an older interface number, so Retail listed them as out of
  date and did not load them unless you allowed that. They now name the numbers your Forever Flip names.

## [3.9.0](https://github.com/ErorNya/ForeverFlip/releases/tag/v3.9.0) - 2026-12-29

**Forever Flip 0x39 + Sync 0xAG**

- **Check the download before running Sync.** The 0xAG files are unsigned. Compare the
  SHA-256 with the digest beside `ForeverFlipSync.exe` or `ForeverFlipSync-linux-x86_64` on the release page.

### Added

- **Sync is a program on Linux too.** Take `ForeverFlipSync-linux-x86_64` from the release, allow it to run and start it. It is one file and needs
  no Python. **Install Sync…** under Settings puts it into the application menu with its icon, and Uninstall on that entry's right-click menu removes it.
  Until now Linux could run Sync only from its sources.
- **Auto-update Sync works on Linux.** As on Windows, Sync compares the new file with the SHA-256 on GitHub, tries whether it starts, puts it in place
  and restarts. If the new version stops twice in its first minute, the previous one comes back. A copy that runs from the sources is still never
  replaced: its line under GitHub updates now has **Open release**.
- **Sync finds the game on Linux by itself.** It looks in the prefixes of Wine, Lutris, Faugus, Bottles, Heroic and Steam and on your local disks, so
  you no longer have to choose the folder unless it finds several.

### Changed

- **The window looks like the rest of your Linux desktop.** It uses the desktop's own fonts and scale and follows its light or dark theme. It was always
  dark before.
- **Sync shares only the scans you send.** In 0x39 press **Send my scan to the community** in the settings of Forever Flip after a full scan and
  agree to the reload. Sync picks the scan up by itself and shares it on GitHub, as long as you are signed in and **Share my full scans
  publicly** is on. A scan an older Forever Flip kept is still shared.
- **A linked Sync asks the site for sales a day and the hours watched,** because Forever Flip 0x39 works out the Sale chance of the whole lot
  itself. Forever Flip 0x38 still gets the prices in the format it reads. Nothing changes without a linked account.
- **The window opens sooner.** Placing its sections started the same work again inside itself, up to eight times deep. It now runs once at a
  time, and on Linux the first picture took about 0.12 s where it took 0.24.

### Fixed

- **Sync names the right setting when there is no scan to share.** With Forever Flip 0x38 or older it asked for the Send my scan to the community button,
  which only 0x39 has. Now it names the switch those versions have.
- **Sync no longer trips over its own update.** Between the download of a new version and the restart, the running copy read the parts it had not used
  yet from the new file, which could end in an error. It now reads them from its own.
- **Sync on Linux trusts the certificates your system trusts.** A certificate that a company proxy added to the system was refused, and the advice in the error
  was about Windows.
- **Realms with Cyrillic or Korean names no longer share one price file.** Every letter outside A to Z became a dash, so two realms with names of the
  same length wrote over each other's community prices. Each now has a file of its own.
- **Sync keeps your settings when another program holds their file.** An antivirus or a backup could lock it for a moment. Sync then took the
  settings for empty and saved the empty ones. Now it tries again, uses its last good copy, or says that it cannot start yet.
- **You are told when GitHub ends your sign-in.** If you revoked the access or it expired, Sync kept trying and showed only an error. Now the window asks
  you to sign in again, your scans wait, and downloads go on.
- **Your GitHub sign-in goes to GitHub alone.** GitHub sends some downloads on to a storage server, and Sync passed the token along to it.
- **A PC clock that is off no longer stops the prices of a linked Sync.** Sync compared its own clock with the site's. It now counts in the site's time.
- **A GitHub outage no longer makes Sync ask the site too often.** It keeps to the pause the site asked for.

### Development

- `tools/build_sync_helper.py` builds on Linux too, and CI builds and starts that file on Ubuntu 22.04 and the newest one.
- `tools/check.py` runs each test file in a process of its own, four at a time, because the tests that open the window mostly wait. The tests take
  18 s where they took 80. `FF_JOBS=1` runs them one after another, and `--tests` leaves pyflakes out.

## [3.8.0](https://github.com/ErorNya/ForeverFlip/releases/tag/v3.8.0) - 2026-12-25

**Forever Flip 0x38 + Sync 0xAF**, the Christmas update

- **Check the download before running Sync.** The 0xAF executable is unsigned. Compare its
  SHA-256 with the digest beside `ForeverFlipSync.exe` on the release page.

### Added

- **Winter from 25 December to 4 January.** The coin in the window wears snow, a few snowflakes stand still in the background, and the line under
  the name says Happy Winter Veil, then Happy New Year from 1 January. While Sync works, a snowflake turns in place of the
  ring. The tray icon stays the same, because it shows how the sync is going.
- **Sync can update itself.** Switch on **Auto-update Sync** in the settings, and a new version is downloaded, checked and started without
  a click. Sync waits for a running sync, a sign-in or an open dialog, and comes back in the tray or the taskbar if it was there. Windows tells you
  once that the new version is installed, or that it is out when the download fails. A version that did not run well on your PC is not installed again by itself. The switch is off by default.
- **Sync keeps a small log file.** `logs/sync.log` in its settings folder (`%APPDATA%\ForeverFlipSync`) holds the last
  lines of the window and the details of a crash, so a problem from last night can still be read. It stays on your PC and
  leaves out your Windows user name, game account, realms, characters, GitHub login and tokens.
- **A new Sync is tried before it replaces yours.** After the download it starts once in the background and checks itself.
  If it cannot run on your PC, the version you have stays.
- **A new Sync that keeps breaking off is taken back.** If it ends within a minute twice in a row, the third start brings
  the previous version back.
- **Copy saved game data daily** is a switch in the settings, off by default. Sync then keeps the last five copies of
  `ForeverFlip.lua`, which holds your price history and journal. The last copy from before a sudden loss is kept as well,
  with the one after it.
- **Report a problem** opens the bug form with your version filled in, and can write one zip with the log, the settings and
  Sync's own check. The zip stays on your PC until you attach it, and leaves out names and tokens.

### Changed

- **A scan GitHub refuses no longer holds up the others.** It is put aside, the rest is shared, and the Sync now button tries it again.
- **Sync waits as long as GitHub or the site asks** when there were too many requests, and tries again right after the PC
  wakes up. A community file that has not changed is not downloaded again.
- **Sync is about 5 MB smaller**, because a picture decoder it never uses is left out.

### Fixed

- **A lost answer from GitHub no longer shares the same scan twice.** Sync looks for the one it already made first.
- **A power cut no longer costs you Sync's settings.** They are written to disk before the old file is replaced, and a copy
  is read when the file is damaged. Before, Sync started as if it were new.
- **An interrupted addon update repairs itself.** If the PC went off at the moment the folders were swapped, the game had
  no Forever Flip. Sync now puts the previous version back at its next look for updates.

### Community data

- **A whole scan with impossible prices is held back even from a trusted player.** When more than a tenth of its prices are ten
  times off the known ones, it is not published. None of the 85 published so far comes near that.
- **Two new accounts can no longer confirm each other.** One of the players behind a scan has to be trusted or to have shared
  a scan at least three days earlier.

### Development

- Python packages come from `requirements-lock.txt` by hash, for the tests and the build. CI also tries Python 3.14.
- `schema.py` numbers the settings and state files, so a later version can change them step by step.

## [3.7.0](https://github.com/ErorNya/ForeverFlip/releases/tag/v3.7.0) - 2026-12-23

**Forever Flip 0x37 + Sync 0xAE**

- **Check the download before running Sync.** The 0xAE executable is unsigned. Compare its
  SHA-256 with the digest beside `ForeverFlipSync.exe` on the release page.

### Added

- **Restart after a Sync update.** Once a new Sync is downloaded, GitHub updates shows Restart
  beside it: one click closes Sync and starts the new one with the same settings. While a sync is
  running it asks you to wait for it first.
- **Windows tells you when a new version is out.** Sync shows a notice once for each new Forever
  Flip or Sync release it finds, when it installs the addon (with /reload or a game restart to load
  it) and when a new Sync is ready to restart, because a line in the log went unseen while Sync sat
  in the tray.

### Changed

- **The Shared Data and Official Prices addons need Forever Flip.** Their TOC files now say so,
  and Sync rewrites an older Shared Data TOC at its next run. With Forever Flip disabled in the
  AddOns list they stay off too, instead of loading their data for nothing. Beside an older Forever
  Flip, which lists the packs as its own optional dependencies, Sync leaves that line out, because the
  two would wait for each other: you can update Sync and the addon in either order.

### Fixed

- **Sync connects on PCs where it said "certificate verify failed: certificate has expired".**
  Windows had not fetched a current root certificate, because the browser never asked it to, so
  Sync failed while GitHub opened fine in the browser. Sync now carries Mozilla's list of root
  certificates and, when that is refused too, checks the connection the way Windows itself does.
  Both still check every certificate. Nothing to set up.
- **A refused certificate says what to fix.** Instead of OpenSSL's text Sync names the cause: the
  PC's clock with both dates, an antivirus or proxy that replaces the certificate (by its name), or
  a server whose certificate expired.
- **One auction house without site prices no longer holds back the others.** With a character in a
  house the site has nothing for, no house got its hourly prices. The others are installed now, the
  prices you already have for that house stay, and Price download names it.
- **Late journal entries reach the site.** A cancelled auction is booked with the time of your click,
  so it can stand behind a newer sale, and Sync skipped it. Sync sends your journal once more after
  this update; the site keeps the entries it already has.
- **Your characters reach the site you linked last.** After signing in to another site account it
  showed no characters, professions or gold until one of them changed. A character upload that failed
  is tried again at the next sync, and a save with more than 60 characters no longer stops the sync.
- **Get 7 day prices waits while the site prepares them.** For a house nobody had asked for lately it
  ended with "the site answered 503". Sync now says it is preparing the prices and asks again for up
  to three minutes.
- **A /reload during a download no longer meets half a file.** Community prices are swapped in whole,
  because the game stopped with a Lua error when it read the file while Sync was writing it.
- **Signing in survives a short network drop.** Your GitHub or site code stays valid for 15 minutes,
  and Sync now goes on waiting for your approval instead of giving up at the first lost answer.
- **Sync finds updates when it starts before the network.** A failed check for a new addon or Sync is
  repeated after 5 minutes, then less often, instead of after six hours. A Sync left in the tray now
  also looks for its own new versions every six hours; it did so only at its start.
- **Restart stays after you press Check now.** With a new Sync downloaded, the check said "up to date"
  and took the button away while the old version was still running.
- **Start in tray with Windows shows when Task Manager turned it off.** The switch stayed on while
  Windows did not start Sync, and switching it off and on did not help. Now it does.
- **A second Sync no longer runs beside one started as administrator.** Both uploaded every scan. The
  second start now says that Sync is running already and where to find it.
- **A game you moved or deleted can be taken off the list.** Choose it in the game list and Sync asks
  whether to remove it.
- **The uninstaller works in a folder with a curly apostrophe in its name,** such as "Asuka’s Games".
- **On Linux the mouse wheel scrolls the window,** and the saved sign-in can no longer be read by other
  users of the computer while it is being written.
- **One failed request no longer stops the community prices for everyone.** The job that checks the
  uploads ended when GitHub dropped a connection, refused a comment or could not hand out one archived
  file. It now goes on with the other uploads and comes back to that one later. It also finds uploads
  behind more than 100 other open issues, and sends a file again when its upload broke off.

### Development

- **Journal checkpoints are version 3 (`JOURNAL_VERSION`),** so every saved journal is read from its
  start once. `_journal_rows` sends everything in file order from the first entry at the mark.
- **`site_link.Busy` and `Preparing` are failures that may pass,** such as 429, 5xx and a pack the site
  is still building. `aggregate.HUB_ERRORS` is the same for GitHub, including JSON cut off halfway.

- **HTTPS goes through `tls.py`.** `main()` installs one urllib handler for every request: OpenSSL
  with the Windows roots plus certifi first, then truststore (Windows' CryptoAPI), and the one that
  worked is tried first for that host. Only a certificate error is retried, before any of the
  request is sent. When both refuse, a HEAD without credentials reads the server's time and the
  certificate this PC sees, only to word the error. `--self-test` lists the two connections and
  fails a build without certifi's roots or truststore; their notices are bundled.

- **Keep in tray on close and Start in tray at login work on Linux.** The tray icon is a
  StatusNotifierItem over D-Bus (`sni_tray.py`, plain Python through jeepney), shown by KDE Plasma and
  the other desktops that follow the protocol; a left click opens the window and its menu has the same
  entries as on Windows. Start in tray at login writes `~/.config/autostart/forever-flip-sync.desktop`,
  which starts this Python and script in the same edition. A second start on Linux shows the running
  window instead of syncing twice (`single_instance.py`, a socket only one copy can hold).

- **Sync is developed on Windows and Linux from the same checkout.** `.gitattributes` keeps text
  files LF on both systems; before it, a Windows checkout wrote CRLF and Linux saw 17 files as
  changed. `python tools/check.py` runs pyflakes and the tests the same way on both, and
  `.githooks/pre-commit` runs it before each commit (`git config core.hooksPath .githooks`).
- **The test of own uploaded scans reads the day's source through `Util.dayLm`,** because the addon
  saves a day with one source without its source pair.

## [3.6.0](https://github.com/ErorNya/ForeverFlip/releases/tag/v3.6.0) - 2026-12-19

**Forever Flip 0x36 + Sync 0xAD**

- **Check the download before running Sync.** The 0xAD executable is unsigned. Compare its
  SHA-256 with the digest beside `ForeverFlipSync.exe` on the release page.
- **Get up to seven days of site prices without an account.** The public download uses the same
  weekly feed for the button, automatic downloads and `--site-prices`. It rejects extra days and
  hourly history, even for the neutral auction house, and keeps the previous file if a check fails.
  Restart WoW after the first installation of the price addon. Use `/reload` for later prices.
- **Choose where Sync keeps your settings.** Portable keeps a data folder beside the executable.
  Full installation uses your Windows profile. Both install the same edition.
- **Follow downloads by auction house.** Sync shows progress and the last result, skips unchanged
  prices and keeps newer snapshots. Get 7-day prices automatically has its own switch.
- **A failed GitHub sign-in says why.** Data sources shows the reason beside Not signed in, such as no
  connection to GitHub, instead of only in the log. Pressing Cancel still shows plain Not signed in.

### Development

- **The release check runs the packaged helper.** It checks for the public edition, a seven-day
  price limit and disabled site account controls before accepting the executable.
- **A portable install passes on Windows runners with short temporary paths.** The test compares
  the resolved data folder with the expected location.
- **The price reader recognises hourly profiles in existing linked packs.** Updating public prices
  keeps a newer local snapshot even when it contains the site's two-week price profile.
- **Advisor's Stock review gets the stock the site counts for your account.** A linked build writes it
  into Plans.lua with the plans, so purchases made on any character show there.
- **Two builds.** `tools/build_sync_helper.py --edition full` builds the maintainer's Sync with the site
  account into `dist/full`; the default, `public`, is the release in `dist`. The builder refuses to
  write either edition into the other one's folder, and the full build does not replace itself with
  a release download.
- **Test runs now isolate their data and process lock.** Each test gets its own temporary aggregator
  folder and clears the optional website-controls override, so a running helper cannot change another
  test's result.
- **Release-name tests use the Sync checkout they are given.** The addon release tools no longer pass
  by loading a second copy of the naming rule from the repository beside it.
