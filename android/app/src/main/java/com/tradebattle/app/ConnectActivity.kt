package com.tradebattle.app

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.widget.Toast

/**
 * Connects the widget with one tap, without copying a key.
 *
 * 1. A tap on a widget without a working key arrives here with [ACTION_START]: the app makes a
 *    random pairing word, keeps it, and opens /widget?app=<word> in the app, which is signed in.
 * 2. There, "Connect the widget on this phone" makes a key, and the site answers with an intent
 *    link (tradebattle://widget-key, extras "key" and "word") that Chrome hands to this package
 *    only. It arrives here as ACTION_VIEW.
 * 3. The key is saved only with the word this app is waiting for (WidgetStore.takePairingWord),
 *    then every widget refreshes and the Widget page says it is connected.
 *
 * The activity is exported because Chrome must reach it; it shows nothing and returns nothing,
 * so another app can at most hand it a key with a word it cannot know.
 */
class ConnectActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val intent = intent
        val data = intent?.data
        when {
            intent?.action == ACTION_START -> start(this)
            intent?.action == Intent.ACTION_VIEW && data?.scheme == SCHEME && data.host == HOST -> receive(intent)
        }
        finish()
    }

    private fun receive(intent: Intent) {
        val key = intent.getStringExtra("key")?.trim().orEmpty()
        val word = intent.getStringExtra("word").orEmpty()
        if (!looksLikeKey(key) || !WidgetStore.takePairingWord(this, word)) {
            Toast.makeText(applicationContext, R.string.connect_stale, Toast.LENGTH_LONG).show()
            return
        }
        WidgetStore.saveKey(this, key)
        Refresh.schedule(this)
        Refresh.now(this)
        Refresh.redrawNow(this) // "Loading this week…" at once, scores when the fetch answers
        Toast.makeText(applicationContext, R.string.connect_done, Toast.LENGTH_SHORT).show()
        openSite(this, "/widget?connected=1")
    }

    companion object {
        const val ACTION_START = "com.tradebattle.app.CONNECT_WIDGET"
        const val SCHEME = "tradebattle" // app/widget.py: ANDROID_SCHEME
        const val HOST = "widget-key" // app/widget.py: CONNECT_HOST

        fun start(context: Context) {
            openSite(context, "/widget?app=" + WidgetStore.newPairingWord(context))
        }

        fun startIntent(context: Context): Intent =
            Intent(context, ConnectActivity::class.java).setAction(ACTION_START)
    }
}

/** A page of the site, in the app (the Trusted Web Activity). */
fun siteIntent(context: Context, path: String): Intent =
    Intent(Intent.ACTION_VIEW, Uri.parse(SITE + path), context, SiteActivity::class.java)

fun openSite(context: Context, path: String) {
    val intent = siteIntent(context, path)
    if (context !is Activity) intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    context.startActivity(intent)
}
