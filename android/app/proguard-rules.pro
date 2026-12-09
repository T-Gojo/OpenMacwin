# MacWinShare Android ProGuard rules

# Keep all MacWinShare classes
-keep class com.macwinshare.** { *; }

# Keep Gson classes
-keep class com.google.gson.** { *; }

# Keep AndroidX classes
-keep class androidx.** { *; }

# Preserve line numbers for debugging
-keepattributes SourceFile,LineNumberTable
-renamesourcefileattribute SourceFile

# Don't warn about missing classes
-dontwarn java.nio.**
-dontwarn android.os.**
