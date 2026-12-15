Open this folder in Android Studio, sync Gradle, and run `app` — or build a debug APK with `gradle assembleDebug` (outputs `app/build/outputs/apk/debug/app-debug.apk`).

In the app's **Settings** tab, enter your `https://` backend URL and `DEVICE_BEARER_TOKEN`, then grant **Notification Access** and battery/alarm permissions.

Default enabled notification packages: Google Messages (`com.google.android.apps.messaging`), Samsung Messages (`com.samsung.android.messaging`), and WhatsApp (`com.whatsapp`). Optional toggles in Settings cover WhatsApp Business (`com.whatsapp.w4b`), Google Pay (`com.google.android.apps.nbu.paisa.user`), PhonePe (`com.phonepe.app`), and Paytm (`net.one97.paytm`). To support additional bank/UPI apps, add their exact package ID to `KNOWN_PACKAGES` in `Config.kt` and `ALLOWED_PACKAGES` in `app/api.py`, then rebuild (do not use wildcard matching).
