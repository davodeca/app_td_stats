package com.tradebattle.app

import android.app.Activity
import android.appwidget.AppWidgetManager
import android.content.ComponentName
import android.os.Bundle

/**
 * Debug builds only: asks the launcher to put one widget on the home screen, the way an app's "Add widget"
 * button would (the launcher then shows its own Add dialog):
 *   adb shell am start -n com.tradebattle.app/.PinActivity --es widget week|you|rival|desk|orders|hours
 * Gives the widgets a made-up key first if they have none, so they fetch from the stand-in server
 * (a debug build built with -PtbWidgetSite).
 */
class PinActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = WidgetStore.prefs(this)
        if (prefs.getString("key", null) == null) prefs.edit().putString("key", "tbw_" + "p".repeat(43)).commit()
        val receiver = when (intent.getStringExtra("widget")) {
            "you" -> YouWidgetReceiver::class.java
            "rival" -> RivalWidgetReceiver::class.java
            "desk" -> DeskWidgetReceiver::class.java
            "orders" -> OrdersWidgetReceiver::class.java
            "hours" -> HoursWidgetReceiver::class.java
            else -> TradeBattleWidgetReceiver::class.java
        }
        getSystemService(AppWidgetManager::class.java).requestPinAppWidget(ComponentName(this, receiver), null, null)
        finish()
    }
}
