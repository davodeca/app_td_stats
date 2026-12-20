package com.tradebattle.app

import android.app.WallpaperColors
import android.app.WallpaperManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.graphics.BitmapFactory
import android.os.Handler
import android.os.Looper
import java.io.File

/**
 * Debug builds only: makes files/wallpapers/<wall> the test phone's wallpaper, waits until Android has worked
 * out its colours, and writes files/shots/wallpaper.txt with what the widget then reads (backdrop).
 */
class WallpaperReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val result = goAsync()
        val app = context.applicationContext
        val out = app.getExternalFilesDir("shots")!!
        val manager = WallpaperManager.getInstance(app)
        val main = Handler(Looper.getMainLooper())
        var finished = false
        fun finish(why: String) {
            if (finished) return
            finished = true
            val colors = manager.getWallpaperColors(WallpaperManager.FLAG_SYSTEM)
            val about = colors?.let { c ->
                "hints=${c.colorHints} " + listOfNotNull(c.primaryColor, c.secondaryColor, c.tertiaryColor)
                    .joinToString(" ") { "#%06X(%.2f)".format(it.toArgb() and 0xFFFFFF, it.luminance()) }
            }
            File(out, "wallpaper.txt").writeText("${intent.getStringExtra("wall")} $why $about ${backdrop(app)}\n")
            result.finish()
        }
        val listener = object : WallpaperManager.OnColorsChangedListener {
            override fun onColorsChanged(colors: WallpaperColors?, which: Int) {
                if (which and WallpaperManager.FLAG_SYSTEM != 0) {
                    manager.removeOnColorsChangedListener(this)
                    main.postDelayed({ finish("colours") }, 500)
                }
            }
        }
        manager.addOnColorsChangedListener(listener, main)
        main.postDelayed({ manager.removeOnColorsChangedListener(listener); finish("timeout") }, 8000)
        val picture = BitmapFactory.decodeFile(File(app.getExternalFilesDir("wallpapers"), intent.getStringExtra("wall")!!).path)
        Thread { manager.setBitmap(picture, null, true, WallpaperManager.FLAG_SYSTEM) }.start()
    }
}
