# TradeBattle for Android: the app and its home-screen widget

A web app cannot put a widget on a phone's home screen, so this is a small native app.

- **The app** opens the live site full screen in Chrome (a Trusted Web Activity), with no
  address bar. Chrome allows that because the site lists this app's package and signing
  certificate at `/.well-known/assetlinks.json` (`app/widget.py`, `ANDROID_CERT_SHA256`).
- **The widget** (Jetpack Glance) shows this week: each player's return in their colour,
  who leads, the time left to Sunday's close and the scoreboard's status line. It reads
  `GET /widget.json` about every 30 minutes. A tap opens the app.
- **The widget key.** The widget cannot use the browser's sign-in, so it reads the scores with
  a key of its own: make one on the site's Widget page (footer link), then paste it into the
  widget when it is placed. The key can only read this week's scores. The app keeps it in its
  private storage, never backed up or copied to a new phone; the server keeps only its SHA-256.

There is no iPhone widget: that needs a Mac with Xcode and an Apple developer account
($99 a year), and cannot be built on Windows.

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
4. On the site, open **Widget** (footer), make a key and copy it.
5. Long-press the home screen, add the **TradeBattle / This week** widget, paste the key, Save.

An update is a newer APK installed over the old one (raise `versionCode` in
`app/build.gradle.kts`); the key and the sign-in stay.
