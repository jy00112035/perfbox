plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.youdoo.perfbox.recorder"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.youdoo.perfbox.recorder"
        minSdk = 26
        targetSdk = 34
        versionCode = 311
        versionName = "0.3.11"
    }

    buildFeatures {
        buildConfig = true
    }

    // 与 executor-app 共用同一份证书，后续 signature 级权限才成立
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

// 一期不引入任何第三方依赖
dependencies {
}
