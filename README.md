# cclips

Replay-buffer clipping, a built-in editor, a target-size compressor and one-click share links, all on top of ffmpeg.

![cclips mascot](assets/mascot.png)

## What's new in 1.6.2
- cclips moved to its new GitHub name, `cclipsCCRPZ/cclips`. Updates and website links now point there.

## What's new in 1.6.1
**Your game comes first: better fps and a steady mouse cursor**
- cclips never leaves a recorder running any more. Until now, a crash or a forced close in Task Manager left it recording unseen, and every time added one more. Leftovers from older versions are stopped when cclips starts.
- The recorder no longer runs at a higher priority than your game, and no longer spreads its work over every CPU thread.
- While replay is on, the overlay is drawn into clips at low priority instead of at full speed during your game.

**Clipping in games**
- On a busy PC a clip could end before you pressed the key. cclips now waits until the recording has really reached that moment.
- When a game goes full screen or you alt-tab, the capture restarts. The footage from before is kept for a while, so you can still clip it.

**Keyboard overlay presets**
- Save your own key layouts with a name, switch between them, rename or delete them. Just put a space between keys (`Q W E | A S D`, where `|` starts a new row). Combos work with spaces too.

**New controller look**
- Solid controllers with separate triggers that turn red as you press, a curved gauge with the exact percentage, and sticks with a disc that follows your thumb. New white cclips design, now the default for Xbox style pads.

**Lighter on your PC**
- AMD graphics cards: the picture now stays on the card from capture to encoding. Before, the processor copied and converted every frame. If a card cannot do this, or the picture looks wrong, cclips goes back to the old way by itself.
- Mouse movement for the overlay is read in blocks, so fast gaming mice cost next to nothing.
- The freeze check starts far fewer helper processes, and the overlay preview rests while you play.
- Hotkeys no longer use a keyboard hook. cclips only looks at its own keys, so it cannot delay or swallow Stream Deck, media or game keys any more.
- On a still desktop cclips nudges the screen once instead of ten times in a row (a possible cause of a flickering cursor).
- Settings > Performance shows how much CPU cclips uses right now, and how it is recording.

## What's new in 1.6.0
**New tools**
- GIF maker: pick a part of any video, set width, frame rate, speed and a caption, add a boomerang, and keep it under a size limit such as 10 MB.
- Video to MP3: takes your clips and any other video on your PC. Also M4A and WAV, many files at once, game sound or microphone only.

**Clips**
- Every clip shows its size in MB on the picture, before you open it.
- The Back button is at the top right when you watch a clip.

**Editor**
- New tidy layout: video on the left, one panel with Audio, Text and images, and Export on the right, one toolbar, and a timeline over the full width.
- Text with a % sign no longer makes the export fail.

**Compressor**
- Shows all your clips by itself. Click the ones you want. Other videos can still be added or dropped in.

**Website**
- The cclips website is in the `docs` folder. To put it online: GitHub repo > Settings > Pages > Deploy from a branch > `main`, folder `/docs`.

**Credit**
- "ccrepz made this" in the corner of the side bar.

**Links**
- Faster links: cclips measures your upload speed and makes a smaller copy first when that gets you the link sooner. Choose Full quality to send the clip as it is.

## What's new in 1.5.0
**Overlay**
- The overlay now reliably ends up in the clip. A clip appears in your folder once its overlay is drawn in, so you can no longer open it too early.
- It is drawn even if you pressed nothing, no longer waits for a recording to end, and leaves the controller out when none is connected.
- Controllers have real triggers, in line with the bumpers. They press down and fill up, with the percentage next to them.
- Mouse movement keeps working after you change overlay settings.

**Clips and notifications**
- Clips end at the moment you press the key, so the notification for that clip is not in it.
- Notification cards are now solid windows, which is what Windows needs to keep them out of recordings.
- The small screen nudge used for still screens runs far less often (a possible cause of a cursor ghost).
- Turning replay on right after opening cclips can no longer fail.

**Editor and scrolling**
- A split shows on the timeline at once, with a gap between the blocks. Backspace deletes the selected block.
- The mouse wheel never changes a slider or list any more, and no longer gets stuck inside lists.

**Compressor**
- AV1 with a bitrate or a target size works again.
- Two queued files with the same name no longer overwrite each other.
- A preset now resets every option, and files that are already small still get smaller.

## What's new in 1.4.0
**Stutter with sound on: fixed**
- Newer ffmpeg versions pause the screen capture whenever the sound runs a little behind, so clips played as short bursts with gaps (the status line showed up to "90% uneven"). Picture and sound are now recorded separately on one shared clock.
- The screen now sets the capture pace. Before, a coarse Windows timer held capture at about 66 fps even at 120 or 144.
- A microphone or headset that hangs or is unplugged can no longer freeze the picture. The sound recorder restarts by itself.
- Sound and picture line up to within a few milliseconds.
- "Target file size" exports with x264 work again on new ffmpeg versions.

**New overlays, only in your clips**
- Never shown over your game. Inputs are drawn into the finished clip in the background, in any capture mode including exclusive fullscreen.
- Live preview on the Overlays page, with a demo or with your own inputs.
- Controller designs: Xbox 360, Xbox One, Xbox Elite, PS3, PS4 and PS5, or automatic. Each trigger shows exactly how far it is pressed, in percent.
- PS4 and PS5 pads are read directly, by cable or Bluetooth.
- Keyboard layouts (WASD, numbers, arrows, fighting game, full keyboard, custom), mouse movement, wheel, side buttons and clicks per second.
- Only the keys on your chosen layout are read. Inputs stay in memory and are never written to disk.

**Also new**
- Discord Rich Presence (Settings > Behaviour).
- Notifications appear the moment you press the key, and you choose how long they stay (0.5 to 10 seconds).

## What's new in 1.3.0
**Smoother clips**
- Fixed a 13 to 27 ms hitch once a second in every saved clip. The buffer's pieces are now joined as one continuous stream, so every frame keeps its exact time.
- NVIDIA: the picture goes from capture to the encoder without leaving the graphics card. If that is not possible cclips uses the standard path by itself.
- Better default quality (18), better NVENC preset, correct BT.709 colours.
- Alt-tabbing a few times no longer switches you to the slow GDI capture for good.

**Always fresh clips**
- A dead capture is noticed after about 4 seconds by counting real frames. A picture that is stuck while the screen moves is noticed too. Both restart the capture.
- cclips refuses to save old footage as a new clip, and clips now end at the key press.
- Optional: *Never repeat footage* (Settings > Capture).

**Recordings cannot get lost**
- Turning replay off, quitting, a full disk, a capture crash or cclips being killed: the recording is saved, or rescued at the next start. After a crash the recording carries on by itself in a second file.
- A replay buffer folder you choose is never emptied. cclips only works in its own `cclips_buffer` folder inside it.

**New look**
- New theme, home screen, icons, clip grid and mascot.
- Sliders: click or drag anywhere. Settings save and apply by themselves.
- New notifications for clips, recordings, screenshots and problems, plus a REC timer. They are kept out of your recordings (Windows 10 2004+).
- HEVC recordings stay HEVC. Updates are checked against GitHub's SHA-256 before installing, and cclips opens again after updating.

## What's new in 1.2.3
- Freeze watchdog: if the capture freezes (alt-tab, resolution or display change, driver hiccup) cclips notices within about 8 seconds, restarts it and starts a fresh buffer, so clips never contain stuck footage.
- If the capture keeps freezing, cclips switches to a steadier one on its own (Desktop Duplication, then GDI; then CPU encoding, then 30 fps) and logs it on the Errors page.
- If the recorder process dies for any reason it is restarted automatically (up to 5 times in 3 minutes).
- Every saved clip is checked, and if it is broken it is rebuilt with repaired timestamps.

## What's new in 1.2.2
- Recording uses Desktop Duplication (GPU) by default, which is smoother than GDI and captures fullscreen games, not just borderless windows. Existing installs are switched over once. If it fails, cclips falls back to GDI by itself.
- Lighter, lower-latency graphics-card encoding (NVENC) to cut frame drops.
- Opening cclips again (desktop icon, Start menu) brings the running copy back from the tray instead of showing an error. Closing with X shows a tray notice every time.
- Volume sliders go up to 400%. 100% is exactly what Windows sends.

## What's new in 1.2.1
- The X button hides cclips to the tray (recording and hotkeys keep running). Quit from the tray icon.
- New clips get a **Mix** track first (game + mic together), so any player, Discord or the built-in viewer plays both. The separate Desktop and Mic tracks are still there for the editor. Older clips get a mixed preview in the viewer automatically.
- The viewer's seek bar jumps where you click. Arrow keys skip 5 seconds.
- Clips page: Ctrl/Shift-click or Ctrl+A to select several, Delete key or the red button to delete them (Recycle Bin, gone from your folder).

## What's new in 1.2.0
- **One key for clip and record:** turn on "one-key" in Settings > Hotkeys. Tap = save a clip, hold = start/stop recording.
- **Logo pop-up** in a screen corner for 1 second when a clip is saved (off switch in Settings > Behaviour). It shows over borderless/windowed games, not over true exclusive fullscreen.
- **Everything is a switch, slider or dropdown.** No typed numbers or device names.
- **Audio devices:** every recording device and every playback device (speakers, headset) is listed. Picking a playback device records exactly what it plays (needs `pyaudiowpatch`, installed by run.bat). Stereo Mix and virtual cables still work.
- **Click a clip to watch it** full size with nothing over the picture. Edit button bottom right (or press E).
- **Editor lanes:** video filmstrip plus one lane per audio track. Click a block, press S (or the scissors) to split, Delete to remove: deleted audio is silent in the export. Ctrl+Z undoes. Loudness up to 400% on export. Save as a new clip or replace the original (backup kept).
- **Smoothness:** recording uses your graphics card (NVENC/AMF/QuickSync) automatically when one works, at normal CPU priority. Settings > Performance.
- **Update everything in the app:** app update (installer or zip) and ffmpeg, Settings > Updates and ffmpeg.
- Window opens maximized (or fullscreen/normal, your choice).

## Run it (Windows 10/11)
1. Install Python 3.10+ from python.org (tick "Add to PATH").
2. Double-click `run.bat`. First launch installs the packages, then opens cclips.
3. cclips offers to download ffmpeg the first time (or drop `ffmpeg.exe` + `ffprobe.exe` into an `ffmpeg` folder next to it).
4. Want a single `.exe`? Run `build.bat` (output: `dist\cclips\cclips.exe`).
5. Want a real installer? Install Inno Setup 6, then run `make_installer.bat` (output: `dist\cclips-setup-<version>.exe`). Put `ffmpeg.exe` + `ffprobe.exe` in an `ffmpeg` folder first to bundle them.

## First-time setup (2 minutes)
- **Settings > Audio**: pick *Desktop audio* and *Microphone*, or press Auto-detect.
  Desktop audio needs a loopback device. Easiest: Windows Sound settings > Recording > right-click > Show disabled devices > enable **Stereo Mix**.
  No Stereo Mix on your PC? Install *virtual-audio-capturer* or *VB-Cable* and pick it. They are recorded as two tracks, so you balance them in the editor.
- **Settings > Capture**: *Whole display* + *Desktop Duplication* records fullscreen and borderless games. *One window* records one window only.
  Use NVENC / AMF / QuickSync to keep games smooth. If a GPU encoder or capture method fails, auto-fix switches to a working one.
- **Settings > Storage** sets where clips go. **Settings > Behaviour** has "start the replay buffer when cclips opens" and "start with Windows".
- Hotkeys (changeable): **F9** saves the last N seconds, **F10** starts/stops a full recording, **F11** takes a screenshot.

## Pages
| Page | What it does |
|---|---|
| Home | One-click tiles: start/stop instant replay, save replay, record, screenshot, new edit, open project, compress, open folder. Shows recent clips, running jobs, recent exports and projects. |
| Clips | Thumbnails of clips and recordings (mp4/mkv/webm). Edit, **Show in folder**, **Copy clip** (copies the file itself), Copy path, **Share link**, Delete. |
| Editor | Split (S), delete segment (Del), drag edges to trim, I/O, frame step, zoom, **undo/redo** (Ctrl+Z / Ctrl+Y), **markers** (M, `[` and `]` to jump), **J/K/L** scrub and play (L again = 2x, 4x, 8x). **Layers**: text, pictures/stickers (any PNG) and GIFs with start/end times. Per-track volume, mute and ms offset. **Projects** (`.cclips`, Ctrl+S / Ctrl+O) with autosave backups every minute. Exports run in the Queue. |
| Compressor | Drop files in, pick a preset (Balanced, High quality, Small file HEVC, Share under 8/10/25/50 MB) or go custom: target file size, constant quality or target bitrate. H.264, HEVC, AV1 or VP9, software or GPU encoder, MP4/MKV/WebM, audio mixed, kept as tracks or removed. |
| Convert | GIF maker (range, width, fps, speed, caption, boomerang, size limit) and Video to MP3 / M4A / WAV, for your clips and any other video. |
| Queue | Every export and compression. Limits on how many run at once (Settings > Performance), cancel, show in folder, history. Heavy jobs wait while you are recording. |
| Share | Uploads to a free host and copies a link anyone can open in a browser. Mixes audio and shrinks to the host's limit first. |
| Overlays | Keyboard, mouse and controller overlays for your clips, with a live preview, input history and combos. |
| Errors | Clip health scan + **auto-fix**, and the event log. |
| Settings | Categories with a search box: Behaviour, Capture (H.264/HEVC, quality or bitrate, MP4/MKV, buffer segment length), Audio (devices and volumes), Hotkeys (clip F9, record F10, screenshot F11), Storage (folders, file name template, free-space guard, cache and clean-up), Performance, Appearance, Updates and ffmpeg. |

**File names** use a template, default `{game} {date} {time} {kind}`. `{game}` is the window that was in front when you saved.
**Screenshots** (F11 or the Home tile) go to `Screenshots` inside your clips folder; optionally pick an area and copy to the clipboard.
**Disk guard**: the replay buffer stops writing when free space drops under your limit. Clips are never deleted automatically.

## Audio bitrate guide (also inside the app)
| kbps | Use it for |
|---|---|
| 64 | Voice only / squeezing under a strict size limit |
| 96 | Small clips, fine for normal game audio |
| **128** | **Recommended for sharing / exporting** |
| **160** | **Recommended for recording** (default) |
| 192 | Music-heavy clips |
| 256 / 320 | No audible gain for clips in AAC, wastes size |
Bitrate is per track. "Auto" in the editor picks 128 and only drops to 96/64 when the size budget is tight.

## Auto-fix
Checks: damaged/truncated files, index at the end of the file, non-H.264 video, wrong pixel format, non-AAC audio, audio/video start offset, decode errors, and multiple audio tracks (Discord and browsers only play the first).
Repairs are verified before they replace the original; originals go to a hidden `.cclips_backup` folder. New clips are checked and repaired automatically (switch off on the Errors page). Recorder problems (missing audio device, GPU encoder or capture method failing) are repaired by falling back and are logged in the Event log.

## Overlays
Turn on "Add the overlay to my clips" on the Overlays page. A job in the Queue draws the inputs into the clip (your graphics card does the encoding), then the clip appears in your folder. Recordings over 5 minutes appear first and get the overlay afterwards. If anything goes wrong, you get the clip without the overlay. "Keep a copy without the overlay" keeps both.
Xbox pads use XInput. PS4 and PS5 pads are read directly. A PS3 pad needs a driver that makes it act like an Xbox pad. Xbox Elite paddles are not reported by Windows separately from the buttons they are mapped to.
Combos: name + comma-separated sequence + time window, e.g. `DOWN,RIGHT,A` or `LMB,LMB,RMB`. `CTRL+C` is a chord.

## Discord Rich Presence
The application ID is `DISCORD_APP_ID` in `cclips_app/core.py`. Anyone can use their own in Settings > Behaviour. The picture comes from `assets/mascot_head.png` in this repository.

## Updates
The refresh-circle button (top right) checks for updates on launch and every 6 h, spins while checking, and turns **green** with "Update available" when a newer version exists. Click it to open the download.
Set the source in Settings > Updates: a GitHub `owner/repo` (uses the latest Release tag, e.g. `v1.2.0`) or a URL to a `version.json`:
`{"version": "1.2.0", "url": "https://example.com/cclips-1.2.0.zip", "notes": "What changed"}`

## Sharing and privacy
Links are public to anyone who has them and cannot be deleted from cclips. Hosts are free third-party services (Litterbox: temporary, up to 1 GB; Catbox: permanent, up to 200 MB). Don't share clips showing private info. You are asked to confirm before the first upload.

## Files
Settings, logs, thumbnails: `%APPDATA%\cclips`. Clips: `Videos\cclips` unless changed. `python selftest.py` tests the engine and `python uitest.py` the window and `python comptest.py` the compressor, all with synthetic video.

## Publishing updates automatically (GitHub Actions)
Push a tag and GitHub builds the installer and makes the release:
`git tag v1.6.2` then `git push origin v1.6.2`. The workflow is in `.github/workflows/release.yml`.
