# Started by the Mac over ADB (app_process) by its class name, so nothing in the
# app itself refers to it.
-keep class com.nothing.airshare.ShellBridge {
    public static void main(java.lang.String[]);
}

# Readable stack traces in bug reports.
-keepattributes SourceFile,LineNumberTable
