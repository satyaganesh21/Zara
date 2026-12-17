# Zara Tauri client

This is a Tauri 2 desktop/mobile shell around Zara's existing Flask-served frontend. The frontend is not copied: `src-tauri/tauri.conf.json` points the Tauri asset bundle at `../zara-assistant/templates`.

## Windows desktop development

Prerequisites: Node.js/npm, Rust with the MSVC toolchain, and Microsoft Edge WebView2 Runtime.

```powershell
cd zara-app
npm install
npm run tauri dev
```

The Tauri development command starts the existing Python backend from the workspace root and opens the Zara UI in a native window. Build a Windows installer with `npm run tauri build`.

## Android

See [ANDROID.md](ANDROID.md) for SDK setup, microphone/network permissions, and the backend connection/security requirements. Android builds require Android Studio's SDK/NDK and a Rust Android target.
