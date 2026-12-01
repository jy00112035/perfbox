plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.youdoo.perfbox.executor"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.youdoo.perfbox.executor"
        minSdk = 26
        targetSdk = 34
        versionCode = 320
        versionName = "0.3.20"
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
