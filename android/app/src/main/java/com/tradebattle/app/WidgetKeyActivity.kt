package com.tradebattle.app

import android.app.Activity
import android.appwidget.AppWidgetManager
import android.content.ClipboardManager
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import com.google.androidbrowserhelper.trusted.LauncherActivity

/**
 * Where the widget key is pasted. Opens when a widget is placed (unless a key is already
 * saved), and when the widget says its key was not accepted.
 */
class WidgetKeyActivity : Activity() {
    private var widgetId = AppWidgetManager.INVALID_APPWIDGET_ID

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        widgetId = intent?.getIntExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, AppWidgetManager.INVALID_APPWIDGET_ID)
            ?: AppWidgetManager.INVALID_APPWIDGET_ID
        setResult(RESULT_CANCELED, result()) // backing out of placement removes the widget again

        val placing = intent?.action == AppWidgetManager.ACTION_APPWIDGET_CONFIGURE
        if (placing && WidgetStore.key(this) != null && WidgetStore.read(this).problem != Problem.KEY) {
            Refresh.schedule(this) // a second widget, or the same key: nothing to ask
            Refresh.now(this)
            setResult(RESULT_OK, result())
            finish()
            return
        }

        setContentView(R.layout.activity_widget_key)
        val field = findViewById<EditText>(R.id.key)
        val problem = findViewById<TextView>(R.id.problem)

        fun say(message: Int?) {
            problem.visibility = if (message == null) View.GONE else View.VISIBLE
            if (message != null) problem.setText(message)
        }

        findViewById<Button>(R.id.paste).setOnClickListener {
            val clip = getSystemService(ClipboardManager::class.java)?.primaryClip
            val text = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString()?.trim().orEmpty()
            if (looksLikeKey(text)) {
                field.setText(text)
                say(null)
            } else {
                say(R.string.key_clipboard_empty)
            }
        }

        findViewById<Button>(R.id.get).setOnClickListener {
            // The Widget page, in the app (signed in already if this phone uses TradeBattle).
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("$SITE/widget")).setClass(this, LauncherActivity::class.java))
        }

        findViewById<Button>(R.id.save).setOnClickListener {
            val key = field.text.toString().trim()
            if (!looksLikeKey(key)) {
                say(R.string.key_wrong)
                return@setOnClickListener
            }
            WidgetStore.saveKey(this, key)
            Refresh.schedule(this)
            Refresh.now(this)
            setResult(RESULT_OK, result())
            finish()
        }
    }

    private fun result() = Intent().putExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, widgetId)
}
