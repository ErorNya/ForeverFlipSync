# Changelog

## Unreleased

- **A failed GitHub sign-in says why.** Data sources shows the reason beside Not signed in, such as no
  connection to GitHub, instead of only in the log. Pressing Cancel still shows plain Not signed in.
- **Get 7 day prices [Beta] installs a week of prices without an account.** The release build has no
  site sign-in: the button under Auction prices downloads the site's seven-day prices for your
  auction houses and keeps a newer copy already installed. Use /reload in game afterwards.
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
