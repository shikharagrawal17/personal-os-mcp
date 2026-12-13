package com.personal.os
import android.content.Context
object Config {
    private const val PREFS = "personalos"
    fun save(c: Context, url: String, token: String) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("url", url.trim().trimEnd('/')).putString("token", token.trim()).apply()
    }
    fun url(c: Context) = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("url", "") ?: ""
    fun token(c: Context) = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("token", "") ?: ""
}
