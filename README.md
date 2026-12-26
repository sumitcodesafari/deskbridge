# DeskBridge

One keyboard, mouse and clipboard for several Windows and Mac computers.

> Version 0.1. The core is covered by automated tests; the Windows and macOS
> input code still needs testing on real computers.

## 1. Publish it once

1. Create a **public** repository on GitHub.
2. From this folder:

       git init -b main
       git add .
       git commit -m "DeskBridge 0.1"
       git remote add origin https://github.com/YOUR-NAME/deskbridge.git
       git push -u origin main

   (Use `git`, not drag-and-drop upload: the upload page can miss the `.github` folder.)
3. Open the **Actions** tab and wait for "Build ready-to-run apps" to turn green.
   It adds a `ready` folder to the repository.

If the last step fails with a permission error: Settings > Actions > General >
Workflow permissions > "Read and write permissions", then run it again.

## 2. Run it on any computer

Clone the repository (or `git pull`), then double-click:

| Computer | File |
|---|---|
| Windows 10 / 11 | `ready/windows/DeskBridge.exe` |
| Mac with M1 or later | `ready/mac-apple-chip/DeskBridge.app` |
| Intel Mac | `ready/mac-intel/DeskBridge.app` |

The app opens in its own window. Minimise it to keep sharing; closing the window
quits. With auto start on, it starts minimised. Windows needs the Microsoft Edge
WebView2 runtime (included in Windows 11); without it the page opens in a browser.

**First time only**

- **Mac:** allow DeskBridge under System Settings > Privacy & Security >
  *Accessibility* and *Input Monitoring*. After an app update macOS may ask again
  (remove the old entry, then add the new one).
- **Windows:** if asked, allow it through the firewall on private networks.
  SmartScreen may warn because the app is not signed.
- **Pairing:** copy the pairing code from one computer into all the others.
- **Arrange:** drag the boxes to match your desk.

Turn on "Start when this computer turns on" after placing the folder where it
will stay.

## Troubleshooting

| Problem | What to do |
|---|---|
| Computers do not find each other | Type the other computer's IP address under "Addresses" |
| Still not connecting | Allow TCP 24870 and UDP 24871; check VPN local network access with IT |
| Stuck on another computer | Ctrl + Alt + Shift + Esc |
| Anything else | Check `deskbridge.log` in `%APPDATA%\DeskBridge` or `~/Library/Application Support/DeskBridge` |

## Limits

- Cannot wake a sleeping computer.
- Cannot type on the login screen, and on Windows cannot control admin prompts
  or apps running as administrator.
- Copy and paste covers text and images, not files.
- No tray icon: keep the window minimised.
- On a work computer, check that company rules allow sharing input and clipboard.

## Run from source

    pip install -r requirements.txt
    python run.py
    python -m unittest discover -s tests
