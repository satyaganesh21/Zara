# Android client setup

Tauri Android uses the same Zara HTML frontend. The Android project is generated locally because it depends on the installed Android SDK:

```powershell
cd zara-app
npm install
npx tauri android init
```

After initialization, apply the required internet and microphone permissions:

```powershell
.\scripts\ensure_android_permissions.ps1
npm run android:dev
```

Run this from `zara-app` with an emulator or USB-debugging device connected.

## Backend connection and security

The Android app cannot reach the PC backend at `127.0.0.1`; that address refers to the phone itself. Set the saved Zara backend URL in the app to the PC's LAN address, for example `http://192.168.1.20:5000`. The PC backend must be deliberately configured to listen on its LAN interface and the Windows firewall must allow the trusted local network.

Do not expose the current Flask backend to an untrusted network or the public internet. Its assistant routes can trigger local desktop actions and do not currently require authentication. Remote Android use should wait until authentication and transport security are added.
