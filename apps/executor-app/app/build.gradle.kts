plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// 服务器地址在构建期注入：环境变量 PERFBOX_SERVER_BASE 或 -Pperfbox.serverBase=…
// 留空时安装后仍按原来的方式手填（本机开发不受影响）。
val defaultServerBase: String =
    (System.getenv("PERFBOX_SERVER_BASE")
        ?: providers.gradleProperty("perfbox.serverBase").orNull
        ?: "").trim()

android {
    namespace = "com.youdoo.perfbox.executor"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.youdoo.perfbox.executor"
        minSdk = 26
        targetSdk = 34
        versionCode = 324
        versionName = "0.3.24"
        buildConfigField("String", "DEFAULT_SERVER_BASE", "\"$defaultServerBase\"")
    }

    buildFeatures {
        buildConfig = true
    }

    // 两个 APP 必须使用同一份证书，后续 signature 级权限才成立
    signingConfigs {
        create("perfboxDebug") {
            storeFile = rootProject.file("../keystore/debug.jks")
            storePassword = "android"
            keyAlias = "perfbox-debug"
            keyPassword = "android"
        }
    }

    buildTypes {
        getByName("debug") {
            signingConfig = signingConfigs.getByName("perfboxDebug")
        }
        getByName("release") {
            signingConfig = signingConfigs.getByName("perfboxDebug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

// 一期不引入任何第三方依赖：org.json / HttpURLConnection 均为平台 API
dependencies {
}
