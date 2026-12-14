package com.tradebattle.app

import android.appwidget.AppWidgetManager
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.glance.GlanceId
import androidx.glance.action.ActionParameters
import androidx.glance.appwidget.action.ActionCallback
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.OutOfQuotaPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL
import java.net.UnknownHostException
import java.time.Instant
import java.util.concurrent.TimeUnit

/**
 * Fetches /widget.json about every 30 minutes (Android's lower limit is 15) and redraws the widgets.
 * A failed try is retried soon (30 s, 1, 2, 4, 8 and 16 minutes) rather than waiting for the next half hour:
 * a sleeping server or database, or a deploy's restart, answers again within a minute.
 */
object Refresh {
    private const val PERIODIC = "tradebattle-widget-refresh"
    private const val NOW = "tradebattle-widget-refresh-now"
    private const val REDRAW = "tradebattle-widget-redraw"
    private const val REDRAW_NOW = "tradebattle-widget-redraw-now"
    const val RETRIES = 6
    private val online = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    /** Keeps the half-hourly refresh scheduled. Safe to call often: an existing schedule keeps its time. */
    fun schedule(context: Context) {
        val request = PeriodicWorkRequestBuilder<RefreshWorker>(30, TimeUnit.MINUTES).setConstraints(online)
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS).build()
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.UPDATE, request)
    }

    /** One refresh as soon as the phone is online: a new key, a placed widget, a tap on a failed widget. */
    fun now(context: Context) {
        val builder = OneTimeWorkRequestBuilder<RefreshWorker>().setConstraints(online)
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
        // Expedited: runs at once even when the phone holds background work back. Before Android 12 that
        // would need a notification, so older phones take the ordinary queue.
        if (Build.VERSION.SDK_INT >= 31) builder.setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
        WorkManager.getInstance(context).enqueueUniqueWork(NOW, ExistingWorkPolicy.REPLACE, builder.build())
    }

    /** Redraws without fetching, when the countdown's words change (see nextRedrawMs). */
    fun redrawAt(context: Context, closesAt: Instant?) {
        val delay = nextRedrawMs(closesAt, Instant.now()) ?: return
        val request = OneTimeWorkRequestBuilder<RedrawWorker>().setInitialDelay(delay, TimeUnit.MILLISECONDS).build()
        WorkManager.getInstance(context).enqueueUniqueWork(REDRAW, ExistingWorkPolicy.REPLACE, request)
    }

    /** Redraws without fetching: at once after the setup screen changes the look, a little later after an update. */
    fun redrawNow(context: Context, delayMs: Long = 0) {
        val request = OneTimeWorkRequestBuilder<RedrawWorker>().setInitialDelay(delayMs, TimeUnit.MILLISECONDS).build()
        WorkManager.getInstance(context).enqueueUniqueWork(REDRAW_NOW, ExistingWorkPolicy.REPLACE, request)
    }

    /** Stops all reads, once the last widget of every kind is gone. */
    fun cancelIfNoWidgets(context: Context) {
        val manager = AppWidgetManager.getInstance(context)
        val receivers = listOf(TradeBattleWidgetReceiver::class.java, YouWidgetReceiver::class.java, RivalWidgetReceiver::class.java)
        if (receivers.any { manager.getAppWidgetIds(ComponentName(context, it)).isNotEmpty() }) return
        val work = WorkManager.getInstance(context)
        listOf(PERIODIC, NOW, REDRAW).forEach { work.cancelUniqueWork(it) }
    }
}

sealed interface Answer {
    data class Scores(val json: String) : Answer
    data object KeyRefused : Answer
    data class Unreachable(val reason: String) : Answer
}

/** One GET /widget.json. The key goes in the Authorization header, never in the address. */
fun fetchScores(key: String): Answer {
    return try {
        val connection = URL("${BuildConfig.WIDGET_SITE}/widget.json").openConnection() as HttpURLConnection
        try {
            connection.connectTimeout = 20_000
            connection.readTimeout = 75_000 // a sleeping Render server takes about 45 seconds to wake
            connection.setRequestProperty("Authorization", "Bearer $key")
            connection.setRequestProperty("Accept", "application/json")
            connection.setRequestProperty("User-Agent", "TradeBattle-Android/${BuildConfig.VERSION_NAME}")
            when (val code = connection.responseCode) {
                200 -> {
                    val body = connection.inputStream.bufferedReader().use { it.readText() }
                    if (parseBoard(body) != null) Answer.Scores(body) else Answer.Unreachable("unreadable answer")
                }
                401 -> Answer.KeyRefused
                else -> Answer.Unreachable("HTTP $code")
            }
        } finally {
            connection.disconnect()
        }
    } catch (_: SocketTimeoutException) {
        Answer.Unreachable("timed out")
    } catch (_: UnknownHostException) {
        Answer.Unreachable("no internet")
    } catch (e: Exception) {
        Answer.Unreachable(e.javaClass.simpleName)
    }
}

class RefreshWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val context = applicationContext
        val key = WidgetStore.key(context)
        var retry = false
        if (key != null) {
            val now = System.currentTimeMillis()
            when (val answer = withContext(Dispatchers.IO) { fetchScores(key) }) {
                is Answer.Scores -> WidgetStore.saveAnswer(context, answer.json, now)
                Answer.KeyRefused -> WidgetStore.saveProblem(context, Problem.KEY, "HTTP 401", now)
                is Answer.Unreachable -> {
                    WidgetStore.saveProblem(context, Problem.NETWORK, answer.reason, now)
                    retry = runAttemptCount < Refresh.RETRIES
                }
            }
        }
        redrawAll(context)
        return if (retry) Result.retry() else Result.success()
    }
}

class RedrawWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        redrawAll(applicationContext)
        return Result.success()
    }
}

/**
 * After the app is updated, the launcher shows each widget's loading frame until the app draws it again,
 * and Glance's own redraw can fail while its old session winds down ("No session available"). So: fetch
 * now, and redraw a few seconds later from what is saved, even with no network.
 */
class UpdatedReceiver : BroadcastReceiver() {
    private companion object {
        const val LAUNCHER = "com.google.androidbrowserhelper.trusted.LauncherActivity"
    }


    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        // 1.5 (a test build, versionCode 6) could switch this launcher entry off to show another icon,
        // and Android keeps that switch across updates: put it back to the manifest's "on".
        context.packageManager.setComponentEnabledSetting(
            ComponentName(context.packageName, LAUNCHER),
            PackageManager.COMPONENT_ENABLED_STATE_DEFAULT,
            PackageManager.DONT_KILL_APP,
        )
        Refresh.schedule(context)
        Refresh.now(context)
        Refresh.redrawNow(context, delayMs = 5_000)
    }
}

/** A tap on a widget that has no scores to show: try again now, and say so while it runs. */
class RefreshAction : ActionCallback {
    override suspend fun onAction(context: Context, glanceId: GlanceId, parameters: ActionParameters) {
        WidgetStore.markRefreshing(context, System.currentTimeMillis())
        Refresh.schedule(context)
        Refresh.now(context)
        redrawAll(context)
    }
}
