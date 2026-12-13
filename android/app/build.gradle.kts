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
        versionCode = 2
        versionName = "1.1"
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
