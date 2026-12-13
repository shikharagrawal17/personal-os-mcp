Open this folder in Android Studio, sync Gradle and run `app` on your Samsung phone.
Grant Notification Access manually in Android settings. The starter allowlist only includes Google Messages.
To add a bank/UPI app, add its exact package ID to `allowedPackages` in `NotificationCaptureService.kt` and `ALLOWED_PACKAGES` in `app/api.py`, then rebuild. Do not use wildcard package matching.
