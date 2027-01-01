import java.util.Properties
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

// The signing key and its password never enter the repo. They live in a properties file
// outside it (README.md): TRADEBATTLE_SIGNING names it, else ~/.tradebattle-keys/signing.properties.
// The site's /.well-known/assetlinks.json lists this key's SHA-256: sign with any other key
// and the app still opens, but with Chrome's address bar showing.
val signingFile = file(
    System.getenv("TRADEBATTLE_SIGNING")
        ?: "${System.getProperty("user.home")}/.tradebattle-keys/signing.properties"
)
val signing = Properties().apply { if (signingFile.isFile) signingFile.inputStream().use { load(it) } }
if (!signingFile.isFile) {
    logger.warn("TradeBattle: no signing file at $signingFile; this build is signed with Android's debug key.")
}

android {
    namespace = "com.tradebattle.app"
    compileSdk = 35
    buildToolsVersion = "35.0.0"

    defaultConfig {
        applicationId = "com.tradebattle.app"
        minSdk = 26
        targetSdk = 35
        versionCode = 12  // 11 is 1.8; 10 is 1.7; 9 is 1.6; 8 is 1.5; 7 is 1.4.1, built from main to stand in for 1.5 until /start was live
        versionName = "2.0"
        // Where the widgets read /widget.json. Always the live site, except in a debug build given
        // -PtbWidgetSite=http://10.0.2.2:8765 to test against a stand-in on the computer (README.md).
        buildConfigField("String", "WIDGET_SITE", "\"https://tradebattle-4c7k.onrender.com\"")
    }

    signingConfigs {
        if (signingFile.isFile) {
            create("tradebattle") {
                storeFile = file(signing.getProperty("storeFile"))
                storePassword = signing.getProperty("storePassword")
                keyAlias = signing.getProperty("keyAlias")
                keyPassword = signing.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        val key = signingConfigs.findByName("tradebattle")
        getByName("debug") {
            if (key != null) signingConfig = key
            (project.findProperty("tbWidgetSite") as String?)?.let { buildConfigField("String", "WIDGET_SITE", "\"$it\"") }
        }
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = key
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true // Glance draws the widget with Compose
        buildConfig = true // WIDGET_SITE, VERSION_NAME
    }
}

kotlin {
    compilerOptions { jvmTarget.set(JvmTarget.JVM_17) }
}

dependencies {
    implementation("androidx.glance:glance-appwidget:1.1.1")
    implementation("androidx.work:work-runtime-ktx:2.9.1")
    implementation("com.google.androidbrowserhelper:androidbrowserhelper:2.5.0")
}
