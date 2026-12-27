// WebView <input type=file> 选择器：Android WebChromeClient.onShowFileChooser 需要原生 Activity 结果回传，
// 这里只放可单测的 Intent 构造 / 结果解析（WebShellHostTest 覆盖），实际 launcher 在 ShellWebHost 里注册。
package dev.yoli.pam.shell

import android.app.Activity
import android.content.ClipData
import android.content.Intent
import android.net.Uri
import android.provider.MediaStore
import android.webkit.ValueCallback
import android.webkit.WebChromeClient

class FileChooserBridge {
    private var pending: ValueCallback<Array<Uri>>? = null
    private var multiple = false

    fun onShowFileChooser(
        filePathCallback: ValueCallback<Array<Uri>>?,
        fileChooserParams: WebChromeClient.FileChooserParams?,
    ): Boolean {
        if (filePathCallback == null) return false
        pending?.onReceiveValue(null)
        pending = filePathCallback
        return true
    }

    fun consumePending(): ValueCallback<Array<Uri>>? = pending.also { pending = null }

    fun deliver(uris: Array<Uri>?) {
        pending?.onReceiveValue(uris)
        pending = null
    }

    fun isPending(): Boolean = pending != null

    fun setMultiple(value: Boolean) { multiple = value }
    fun isMultiple(): Boolean = multiple

    companion object {
        fun buildIntent(acceptTypes: Array<String>?, allowMultiple: Boolean): Intent {
            val types = acceptTypes?.map { it.trim() }.orEmpty().filter { it.isNotEmpty() }
            val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE)
                if (types.isEmpty() || types.any { it == "*/*" }) type = "*/*"
                else if (types.size == 1) type = types.first()
                else {
                    type = "*/*"
                    putExtra(Intent.EXTRA_MIME_TYPES, types.toTypedArray())
                }
                putExtra(Intent.EXTRA_ALLOW_MULTIPLE, allowMultiple)
            }
            return Intent.createChooser(intent, null)
        }

        fun parseResult(resultCode: Int, data: Intent?): Array<Uri>? {
            if (resultCode != Activity.RESULT_OK || data == null) return null
            val clip: ClipData? = data.clipData
            val out = ArrayList<Uri>()
            if (clip != null && clip.itemCount > 0) {
                for (i in 0 until clip.itemCount) clip.getItemAt(i)?.uri?.let { out.add(it) }
            } else {
                @Suppress("DEPRECATION")
                data.data?.let { out.add(it) }
            }
            return out.takeIf { it.isNotEmpty() }?.toTypedArray()
        }

        fun parseAcceptTypes(raw: String?): Array<String>? {
            val text = raw?.trim()?.takeIf { it.isNotEmpty() } ?: return null
            return text.split(',').map { it.trim() }.filter { it.isNotEmpty() }.toTypedArray()
        }
    }
}
