# Mini Remote for Apple TV

A small, floating, widget-style remote for controlling your **Apple TV from your Mac**, like the remote in your iPhone's Control Center, but on your desktop.

<p>
  <img src="docs/screenshot-full.png" width="210" alt="Mini Remote, full size">
  &nbsp;&nbsp;
  <img src="docs/screenshot-compact.png" width="210" alt="Mini Remote, compact size">
</p>

> **Unofficial project.** Not affiliated with, endorsed by, or supported by Apple Inc. or LG Electronics.
> Apple TV is a trademark of Apple Inc.

## Features

- **Full navigation:** click-pad with OK, Back, Home, play/pause, skip ±10 seconds
- **Power:** wake and sleep the Apple TV (the button turns green when it's on)
- **Open any app** from a list of the apps installed on your Apple TV
- **Type on your Mac keyboard** into search boxes on the TV
- **Now playing:** shows the title of what's on
- **Keyboard shortcuts:** arrows, Return (OK), Esc (Back), Space (play/pause), H (Home), +/− (volume), M (mute)
- **Widget look:** frosted glass and rounded corners, with an **expand/collapse** button
- **Stays on top**, or sits behind your windows like a desktop widget (your choice)
- **Optional LG TV volume:** sends volume and mute straight to an LG webOS TV, for setups where the Apple TV can't control volume
- Finds your Apple TV automatically, opens at login (optional), and has a Dock icon menu for every setting

## Requirements

- macOS 11 (Big Sur) or newer
- An Apple TV (tvOS 15 or newer) on the **same Wi-Fi network** as your Mac
- Python 3.9 or newer. macOS includes it with the Command Line Tools, and the installer will prompt you if they're missing.

## Install

```sh
git clone https://github.com/Haskins94/mini-remote-for-appletv.git
cd mini-remote-for-appletv
./install.sh
```

The installer:
1. sets up a private Python environment inside the project folder
2. creates **Mini Remote** in your user `Applications` folder
3. asks whether it should open automatically at login

### First launch

1. macOS asks to let Mini Remote **find devices on your local network**. Click **Allow**.
2. Mini Remote looks for Apple TVs. If you have more than one, choose which one to control.
3. A **4-digit code appears on your TV**. Type it into the box on your Mac and click **Pair**.
   You may be asked for a second code, which is for "now playing" info.
4. If an LG TV is found, you'll be asked whether to use it for volume. If you say yes, press **Accept** on the TV.

Pairing is one-time. Keys are stored only on your Mac in
`~/Library/Application Support/MiniRemote/` (readable only by your user account).

## Using it

| Action | How |
| --- | --- |
| Move the remote | Drag any empty area |
| Expand / collapse | Arrow button in the top-right corner |
| Show / hide, settings | Click or right-click the **Dock icon** |
| Keep on top vs. behind windows | Dock menu → *Keep on Top of Other Windows* |
| Switch Apple TVs | Dock menu → *Choose a Different Apple TV…* |
| LG TV volume | Dock menu → *Set Up LG TV Volume…* |
| Quit | Dock menu → *Quit*, or ⌘Q |

## Troubleshooting

| Problem | Fix |
| --- | --- |
| "No route to host" / never connects | System Settings → Privacy & Security → **Local Network** → turn on Mini Remote (or *Python*) |
| Volume buttons do nothing | Your Apple TV isn't set to control your TV's volume. Either turn on Apple TV → Settings → Remotes and Devices → **Volume Control**, or use *Set Up LG TV Volume…* |
| LG TV refuses with "blacklisted certificate" | Already handled. Newer LG firmware rejects the shared signed pairing manifest, so Mini Remote pairs with an unsigned one (volume and mute still work). |
| Stopped working after a tvOS update | `./venv/bin/pip install -U pyatv`, then reopen |
| Won't open after a macOS update | Run `./install.sh` again |
| Want to start over | Delete `~/Library/Application Support/MiniRemote/` and reopen |

Logs: `~/Library/Logs/MiniRemote.log`

## Uninstall

```sh
./uninstall.sh
```

## How it works

Mini Remote is a single Python file (`miniremote.py`) with a native macOS interface built with
[PyObjC](https://github.com/ronaldoussoren/pyobjc). It uses Apple TV's remote-control protocols via
[pyatv](https://github.com/postlund/pyatv), and LG's webOS protocol via a small built-in client that borrows its
permission list from [aiowebostv](https://github.com/home-assistant-libs/aiowebostv).
Everything stays on your local network. Nothing is sent to the internet.

## Credits

- [pyatv](https://github.com/postlund/pyatv) by Pierre Ståhl and contributors (MIT)
- [aiowebostv](https://github.com/home-assistant-libs/aiowebostv) by Home Assistant contributors (Apache-2.0)
- [PyObjC](https://github.com/ronaldoussoren/pyobjc) by Ronald Oussoren (MIT)

## License

[MIT](LICENSE)
