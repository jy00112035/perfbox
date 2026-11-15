package com.youdoo.perfbox.executor

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import java.io.File
import java.io.FileNotFoundException

/**
 * 只为把 cacheDir/update 下的 APK 交给系统安装器，不引入 FileProvider 依赖。
 * 导出为 false，靠 FLAG_GRANT_READ_URI_PERMISSION 临时授权。
 */
class ApkProvider : ContentProvider() {
    override fun onCreate(): Boolean = true

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        val name = uri.lastPathSegment ?: throw FileNotFoundException("no file")
        val ctx = context ?: throw FileNotFoundException("no context")
        // 只允许扁平文件名，杜绝目录逃逸
        if (name.contains('/') || name.contains("..")) throw FileNotFoundException(name)
        val file = File(File(ctx.cacheDir, "update"), name)
        if (!file.exists()) throw FileNotFoundException(name)
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY)
    }

    override fun getType(uri: Uri): String = "application/vnd.android.package-archive"

    override fun query(
        uri: Uri, projection: Array<String>?, selection: String?,
        selectionArgs: Array<String>?, sortOrder: String?
    ): Cursor? = null

    override fun insert(uri: Uri, values: ContentValues?): Uri? = null

    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<String>?): Int = 0

    override fun update(
        uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<String>?
    ): Int = 0

    companion object {
        private const val SUFFIX = ".apkprovider"

        fun uriFor(ctx: Context, file: File): Uri =
            Uri.parse("content://${ctx.packageName}$SUFFIX/${file.name}")
    }
}
