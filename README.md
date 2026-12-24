<p align="center">
  <img src="assets/clipvault-logo.png" alt="ClipVault Logo" width="128" />
</p>

<h1 align="center">ClipVault — Permanent Windows Clipboard Vault</h1>

**ClipVault** is a Windows-only, **Apple Liquid Glass**-styled permanent clipboard vault that saves **everything you copy** — text, Unicode/emojis, code, JSON, links, colors, screenshots/images, and copied files/folders — so nothing is ever lost when you copy something else.

Items stored in ClipVault **never expire and never auto-delete**. An item is deleted **only** when you explicitly click Delete.

## Download for Windows (No Python Needed)

1. Go to the **[Releases](../../releases)** page of this repository.
2. Download **`ClipVault.exe`**.
3. Double-click **`ClipVault.exe`** to start ClipVault in a sleek standalone desktop window!
   - *(Tip: Because it's an unsigned indie app, if Windows SmartScreen appears, click **More info → Run anyway**.)*

## Features

- **Captures Everything on Windows**
  - Text, Unicode, emojis, multi-line snippets (`CF_UNICODETEXT` / `CF_TEXT`)
  - Smart auto-detection for **Code** (Python, JS, TS, SQL, HTML, CSS, PowerShell, Bash, Java, C#, C++, YAML), **JSON**, **Links**, **Emails**, and **Colors** (with live swatches)
  - **Images & Screenshots** (`PNG`, `CF_DIB`, `CF_DIBV5`) saved permanently on disk with one-click **`Copy Image`**
  - **Files & Folders** (`CF_HDROP` from File Explorer) with automatic local backup copies (up to 50 MB per file, configurable) and **individual `Copy` buttons on every file/folder row**
- **100% Local & Private**
  - Stored locally in `%LOCALAPPDATA%\ClipVault\` (`clipvault.db` + `media\images` + `media\files`) — zero cloud uploads
- **Apple Liquid Glass UI**
  - Live flowing ocean/lagoon/rose gradient behind crystal-clear frosted glass
  - Outfit + Plus Jakarta Sans + JetBrains Mono typography
  - Convex glossy capsule buttons with spring-bounce physics
  - Full previews shown directly on every card before clicking (`Ctrl+K` instant search, category sidebar, tags, Inspector modal, Diagnostics & Self-Test)

## Run From Source (Windows)

```powershell
git clone https://github.com/Ganesh-970/clipvault.git
cd clipvault
pip install -r requirements.txt
python app.py
```

Or double-click **`Launch ClipVault.bat`** (opens in Edge/Chrome desktop app mode).  
To run silently on Windows startup, press `Win + R`, type `shell:startup`, and add a shortcut to **`Launch Background.vbs`**.

## Build Your Own `ClipVault.exe`

```powershell
pip install pyinstaller pillow
pyinstaller --noconfirm --clean --onefile --noconsole --name ClipVault --icon "assets/clipvault.ico" --add-data "frontend;frontend" --add-data "assets;assets" app.py
```

The standalone executable will be generated at `dist\ClipVault.exe`.  
*(This repository also includes `.github/workflows/build-windows.yml`, which automatically builds and attaches `ClipVault.exe` to GitHub Releases whenever you push a tag like `v1.0.0`.)*

## Running Tests

```powershell
python -m unittest discover -s tests -v
```

## License

MIT License — see [LICENSE](LICENSE).
