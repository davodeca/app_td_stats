package com.tradebattle.app

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.widget.Toast

/**
 * Changes the launcher icon. The site's Appearance page links here (tradebattle://icon?style=...,
 * an intent link naming this package) once a style is picked under Home Screen icon. Exported so
 * Chrome can reach it; any page could open it, so it changes nothing until the person taps Change
 * icon, and takes only the styles Icons.kt knows.
 */
class IconActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val data = intent?.data
        val style = data?.getQueryParameter("style")
        if (intent?.action != Intent.ACTION_VIEW || data?.scheme != SCHEME || data.host != HOST ||
            style == null || style !in Icons.STYLES
        ) {
            finish()
            return
        }
        if (style == Icons.current(this)) {
            Toast.makeText(applicationContext, R.string.icon_already, Toast.LENGTH_SHORT).show()
            finish()
            return
        }
        AlertDialog.Builder(this, R.style.Theme_TradeBattle_Dialog)
            .setIcon(Icons.mipmap(style))
            .setTitle(getString(R.string.icon_title, getString(Icons.label(style))))
            .setMessage(R.string.icon_message)
            .setPositiveButton(R.string.icon_change) { _, _ ->
                Icons.use(this, style)
                finish()
            }
            .setNegativeButton(R.string.icon_not_now) { _, _ -> finish() }
            .setOnCancelListener { finish() }
            .show()
    }

    companion object {
        const val SCHEME = "tradebattle" // app/main.py: android_icon_link
        const val HOST = "icon"
    }
}
