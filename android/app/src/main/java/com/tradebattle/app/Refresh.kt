package com.tradebattle.app

import android.content.Context
import androidx.glance.appwidget.updateAll
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.TimeUnit

/** Fetches /widget.json about every 30 minutes (Android's lower limit is 15) and redraws the widget. */
object Refresh {
    private const val PERIODIC = "tradebattle-widget-refresh"
    private const val NOW = "tradebattle-widget-refresh-now"
    private val online = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    /** Keeps the half-hourly refresh scheduled. Safe to call often: an existing schedule is kept. */
    fun schedule(context: Context) {
        val request = PeriodicWorkRequestBuilder<RefreshWorker>(30, TimeUnit.MINUTES).setConstraints(online).build()
        WorkManager.getInstance(context).enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP, request)
    }

    /** One refresh as soon as the phone is online: after a new key, or when a widget is placed. */
    fun now(context: Context) {
        val request = OneTimeWorkRequestBuilder<RefreshWorker>().setConstraints(online).build()
        WorkManager.getInstance(context).enqueueUniqueWork(NOW, ExistingWorkPolicy.REPLACE, request)
    }

    fun cancel(context: Context) {
        WorkManager.getInstance(context).cancelUniqueWork(PERIODIC)
        WorkManager.getInstance(context).cancelUniqueWork(NOW)
    }
}

sealed interface Answer {
    data class Scores(val json: String) : Answer
    data object KeyRefused : Answer
    data object Unreachable : Answer
}

/** One GET /widget.json. The key goes in the Authorization header, never in the address. */
fun fetchScores(key: String): Answer {
    val connection = URL("$SITE/widget.json").openConnection() as HttpURLConnection
    return try {
        connection.connectTimeout = 20_000
        connection.readTimeout = 75_000 // a sleeping Render server takes about 45 seconds to wake
        connection.setRequestProperty("Authorization", "Bearer $key")
        connection.setRequestProperty("Accept", "application/json")
        connection.setRequestProperty("User-Agent", "TradeBattle-Android/1.0")
        when (connection.responseCode) {
            200 -> {
                val body = connection.inputStream.bufferedReader().use { it.readText() }
                if (parseBoard(body) != null) Answer.Scores(body) else Answer.Unreachable
            }
            401 -> Answer.KeyRefused
            else -> Answer.Unreachable
        }
    } catch (_: IOException) {
        Answer.Unreachable
    } finally {
        connection.disconnect()
    }
}

class RefreshWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val context = applicationContext
        val key = WidgetStore.key(context)
        if (key != null) {
            when (val answer = withContext(Dispatchers.IO) { fetchScores(key) }) {
                is Answer.Scores -> WidgetStore.saveAnswer(context, answer.json, System.currentTimeMillis())
                Answer.KeyRefused -> WidgetStore.saveProblem(context, Problem.KEY)
                Answer.Unreachable -> WidgetStore.saveProblem(context, Problem.NETWORK)
            }
        }
        TradeBattleWidget().updateAll(context)
        return Result.success() // a failed try waits for the next one; the widget says how old its scores are
    }
}
