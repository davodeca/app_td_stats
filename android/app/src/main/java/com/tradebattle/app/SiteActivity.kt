package com.tradebattle.app

import com.google.androidbrowserhelper.trusted.LauncherActivity

/**
 * The site in the app, full screen in Chrome (a Trusted Web Activity): the browser helper's
 * LauncherActivity under this app's own name. The launcher entries in AndroidManifest.xml, one per
 * icon style, all point here, and the app opens it by this name whichever entry is switched on
 * (an entry that is switched off cannot be started).
 */
class SiteActivity : LauncherActivity()
