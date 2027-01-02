import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val signing = Properties().apply {
    val f = rootProject.file("keystore.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

val site = Properties().apply {
    val f = rootProject.file("site.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

android {
    namespace = "com.kk.babaradio"
    compileSdk = 35
    defaultConfig {
        applicationId = "com.kk.babaradio"
        minSdk = 24
        targetSdk = 35
        versionCode = (findProperty("vc") as String?)?.toInt() ?: 4      // 测试自我升级时用 -Pvc=5
        versionName = "1.0.3"
        buildConfigField("String", "SERVER_URL", "\"${site.getProperty("serverUrl", "").trim()}\"")
        buildConfigField("String", "ACCESS_CODE", "\"${site.getProperty("accessCode", "").trim()}\"")
    }
    buildFeatures { buildConfig = true }
    signingConfigs {
        if (signing.containsKey("storeFile")) create("release") {
            storeFile = rootProject.file(signing.getProperty("storeFile"))
            storePassword = signing.getProperty("storePassword")
            keyAlias = signing.getProperty("keyAlias")
            keyPassword = signing.getProperty("keyPassword")
        }
    }
    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    sourceSets["main"].assets.srcDir(layout.buildDirectory.dir("uiAssets"))
}

// 把当前的网页界面打进 APK，作为"服务器连不上、也没有存过界面"时的最后一份
val copyUi = tasks.register<Copy>("copyUi") {
    from(rootProject.file("../ui")) { exclude("README.md", "*.apk") }
    into(layout.buildDirectory.dir("uiAssets/ui"))
}
tasks.named("preBuild") { dependsOn(copyUi) }

dependencies {
    val media3 = "1.6.1"
    implementation("androidx.media3:media3-exoplayer:$media3")
    implementation("androidx.media3:media3-exoplayer-hls:$media3")
    implementation("androidx.media3:media3-session:$media3")
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-ktx:1.9.3")
}
