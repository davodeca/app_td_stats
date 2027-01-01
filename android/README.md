# TradeBattle for Android: the app and its home-screen widget

A web app cannot put a widget on a phone's home screen, so this is a small native app.

- **The app** opens the live site full screen in Chrome (a Trusted Web Activity), with no
  address bar. Chrome allows that because the site lists this app's package and signing
  certificate at `/.well-known/assetlinks.json` (`app/widget.py`, `ANDROID_CERT_SHA256`).
- **The widget** (Jetpack Glance) shows this week: each player's return in their colour,
  who leads, the time left to Sunday's close and the scoreboard's status line. It reads
  `GET /widget.json` about every 30 minutes. A tap opens the app.
- **Shortcuts.** Long-press the app icon: Submit, This week, Challenge, Vote, the same four as
  the web app's manifest, each with the site's own drawing and opening its page in the app.
- **Where it opens** (1.5). The app opens `/start`, which the site sends on to the tab chosen
  under Settings, Appearance, Opens on. Install 1.5 only once the site has `/start` (the
  overnight branch merged and deployed); on an older site the app opens on "Not found".
- **The icon** (1.5). Four launcher icons, the same as the site's Home Screen icon choice:
  Graphite, Glass, Light and Mono (`scripts/make_icons.py` draws them all). Each is a launcher
  entry (`activity-alias`) pointing at `SiteActivity`, the browser helper's LauncherActivity
  under this app's name; exactly one is switched on (`Icons.kt`). Under Appearance, Home Screen
  icon, **Use it in the Android app** sends an intent link to `IconActivity`, which asks first,
  then switches. The app closes for a moment while the icon changes. The Graphite entry keeps the
  launcher name of 1.4 and earlier, so an icon already on a home screen survives the update.
  Android keeps each entry's switch across updates, so after every update `Icons.settle` leaves
  exactly one on: the one picked by hand, else Graphite. Every icon has a monochrome layer, for
  Android 13's themed icons.
- **Version 8** (1.5). 1.4.1 (versionCode 7) was built from main to stand in for 1.5 while the
  live site had no `/start`; 1.5 is versionCode 8 so it installs over it.
- **Version 9** (1.6). The "You and your rival" strip shows every player once the battle has
  three or more (each return short, a dash until there is one), and made taller than one row it
  draws the week as rows, every player in one, like the week widget. Nothing changed on the server.
- **Version 10** (1.7). The widgets stand on glass: a see-through plate over the wallpaper with
  a faint light along the top, a soft shade toward the bottom and a thin rim (`drawable/glass_*`).
  Android gives widgets no blur (the launcher draws them from RemoteViews), so the wallpaper shows
  through sharp, not frosted. **Auto**, the default, picks light or dark glass the way the
  launcher picks the colour of its icon labels (`WallpaperColors`, `Palette.kt`); light glass is
  clearer only on a wallpaper Android marks as light nearly everywhere. On Android 12 and later the
  glass takes the wallpaper's neutral tint and the launcher's own corner radius. The setup screen
  offers Glass (Auto, Dark, Light) or Solid (the old card); every widget turns to glass with the
  update, and a Solid theme picked before is kept under Solid. Each layout fits its rows, lines and
  the time left at the phone's text size. `tests/test_widget.py` checks text contrast over the
  worst wallpaper for each glass. Debug builds add `WidgetShotsActivity` and `WallpaperReceiver`
  (pictures of every widget over test wallpapers) and `PinActivity` (adds a widget to the home
  screen). Nothing changed on the server.
- **Version 11** (1.8). Three widgets read the player's own desk (`DeskWidget.kt`, the `desk` part
  of `/widget.json`): **Desk** (4 x 3) with buttons for the week, the last orders, market hours and
  your days, **Last orders** and **Market hours**. Their buttons work on the home screen without
  opening the app, and the refresh arrow reads the server at once. Market hours are regular hours:
  holidays are not in them. Every widget can be LARP's **Terminal** (Slate, Amber, Phosphor, Navy,
  the site's own colours), and its rows **Roomy** or **Compact**; opened from a widget, the setup
  screen changes every widget or **This one only**. Needs the server's `desk` part: install it
  after the site has it. Glance draws at most ten children in a row or column and drops the rest
  without a word, so long lists sit in a column of their own.
- **Version 12** (2.0). The long-press shortcuts are Submit, This week, Challenge and Vote, each with
  its own icon. Everything else that is new in 2.0 comes from the site: the film, the Admin page, and
  on the widgets a line that says a market vote waits for you (the `status` of `/widget.json`).
- **Alerts** (1.5). The site's push alerts (Settings, Alerts) show as this app's notifications and
  open in it: Chrome hands them over through the browser helper's `DelegationService`, with the
  small icon `ic_notification`. Android 13 and later ask for the permission when the person taps
  **Turn on alerts**.
- **The widget key.** The widget cannot use the browser's sign-in, so it reads the scores with
  a key of its own. A tap on a widget without one opens the Widget page in the app (already
  signed in); **Connect the widget on this phone** makes a key and hands it to the app through
  an intent link that Chrome gives to this package only (`ConnectActivity.kt`). The app takes
  it only with the random pairing word it put in that page's address, once. Pasting a key made
  on the Widget page still works, on the widget's setup screen. The key only reads: this week's
  scores and the player's own days, orders and market hours, never money. The app keeps it in its private storage, never backed up or copied to a new
  phone; the server keeps only its SHA-256.

The iPhone widget is a script for the free Scriptable app (`app/ios_widget.js`, set up on the
Widget page): an app of our own there needs a Mac with Xcode and an Apple developer account.

## Build

Needs JDK 21 and the Android SDK (platform 35, build-tools 35.0.0). On this laptop both live
in `C:\Users\david\Android` (installed 2026-12-13, outside AppData on purpose). From this folder:

```powershell
$env:JAVA_HOME = "C:\Users\david\Android\jdk-21"; $env:ANDROID_HOME = "C:\Users\david\Android\Sdk"; .\gradlew.bat assembleDebug
```

The signed APK is `app\build\outputs\apk\debug\app-debug.apk`. `.\gradlew.bat assembleRelease`
makes `app\build\outputs\apk\release\app-release.apk`, signed with the same key and not
debuggable: that is the one to keep on a phone.

Check which key signed it (the SHA-256 must match `ANDROID_CERT_SHA256` in `app/widget.py`):

```powershell
& "C:\Users\david\Android\Sdk\build-tools\35.0.0\apksigner.bat" verify --print-certs app\build\outputs\apk\debug\app-debug.apk
```

## The signing key

The key and its password live outside the repo, in `C:\Users\david\.tradebattle-keys\`:
`tradebattle.jks` and `signing.properties` (four lines: `storeFile`, `storePassword`,
`keyAlias`, `keyPassword`). `app/build.gradle.kts` reads that file, or the one named by the
`TRADEBATTLE_SIGNING` environment variable. Without it the build is signed with Android's
own debug key: the app still works, but shows Chrome's address bar.

**Back that folder up somewhere safe.** Every update must be signed with the same key. If it
is lost, the app has to be uninstalled and reinstalled, and `ANDROID_CERT_SHA256` changed.

## Install on the phone (sideload)

1. Copy the APK to the phone (USB, Google Drive or a message to yourself).
2. Open it in Files. Android asks once to allow installs from that app: allow it.
3. Open TradeBattle once and sign in as usual.
4. Long-press the home screen and add the **TradeBattle / This week** widget. Its setup screen
   says **Connect with one tap**: tap it, then **Connect the widget on this phone** on the page
   that opens. (Or paste a key made on the Widget page.)

An update is a newer APK installed over the old one (raise `versionCode` in
`app/build.gradle.kts`): open it in Files and tap **Update**. Nothing is uninstalled, so the
sign-in, the widget and its key stay.
