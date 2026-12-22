# Telecue

[![Tests](https://github.com/navi705/telecue/actions/workflows/tests.yml/badge.svg)](https://github.com/navi705/telecue/actions/workflows/tests.yml)

Telecue is a Chrome extension that sends videos from your browser to a Chromecast or Google TV and keeps a queue of what plays next. It does not cast the tab. The TV gets the original video stream (found with [yt-dlp](https://github.com/yt-dlp/yt-dlp)), so you keep full quality, up to 4K60, with no re-encoding and no lag from screen capture.

I built it because I wanted the TV to work like a playlist I control from the PC: right-click a link, pick "play next", and keep browsing.

<p>
  <img src="docs/images/popup.png" width="300" alt="Telecue popup: the TV, the video playing now with quality, seek and volume, and the queue">
  <img src="docs/images/popup-dark.png" width="300" alt="The same popup in dark mode">
</p>

## What it does

- **Queue.** Right-click a page, link or video and choose *Play now*, *Play next* or *Add to end*. When a video ends, the next one starts on its own.
- **YouTube playlists and mixes.** Add a video that you opened from a playlist or a mix, and the videos after it go into the queue in the same order you see on the page. Your own mix stays your own: Telecue reads it from your YouTube tab, so it matches what YouTube shows you. When the list runs out, it asks your tab for more.
- **Quality you pick.** Choose the codec order (AV1, VP9, H.264), the maximum resolution and frame rate, and HDR on or off. You can also switch quality for the current video from the popup.
- **Good audio.** Opus by default, with AAC as a fallback for TVs that need it.
- **SponsorBlock.** Skips sponsor segments, self-promotion and "like and subscribe" reminders. You choose the categories.
- **Player in the popup or the side panel.** Play, pause, seek, previous, next, stop, repeat the current video, volume in percent with 2% steps, and the queue with history. Drag to reorder. The side panel stays open next to the pages while you browse, and the settings open right inside the player.
- **Finds the TV by itself.** No IP address to type in, so it keeps working when your router gives the TV a new address.
- **Keyboard shortcuts.** Global shortcuts work in any program (Windows): Alt+Shift+P to play or pause and Alt+Shift+N for the next video by default, plus previous, volume and mute, and the keyboard's media keys if you want them. You set them in Telecue's own settings by pressing the keys. In the player, Space pauses, the arrows seek and change the volume. Alt+Shift+A adds the current tab to the end of the queue.
- **English and Russian** interface.

It works with YouTube and with most sites that yt-dlp supports, including pages that have their own video player.

<p>
  <img src="docs/images/panel.png" width="300" alt="Telecue in the Chrome side panel: a large picture of the video playing now, the controls and the queue">
  <img src="docs/images/options.png" width="360" alt="Telecue settings: TV, video codecs, resolution, audio, SponsorBlock categories, host, player and keyboard shortcuts">
</p>

## Which TVs work

Any device with Chromecast built in: Chromecast dongles, Chromecast with Google TV, and Google TV or Android TV sets (TCL, Sony, Hisense, Philips and others). Telecue plays through the standard Cast media player that every one of these devices has, so there is nothing to set up per model.

If your TV cannot decode a format, Telecue falls back to the next one in your list: AV1, then VP9, then H.264 for video, and Opus, then AAC for audio. Older Chromecasts top out at 1080p; set the maximum resolution to match.

It does not work with Fire TV, Roku, Apple TV, or Samsung and LG sets that have no Chromecast built in.

## Requirements

- Windows 10 or 11 (Mac and Linux are not packaged yet, see below)
- Google Chrome
- Python 3.11 or newer
- Node.js (yt-dlp needs a JavaScript runtime for YouTube)
- The PC and the TV on the same home network

## Install

1. Download or clone this repository.
2. Open PowerShell in the folder and run the installer. It needs no admin rights:

   ```powershell
   powershell -ExecutionPolicy Bypass -File host\install.ps1
   ```

   It creates a Python environment in `%LOCALAPPDATA%\Telecue`, installs yt-dlp and pychromecast into it, and registers the helper with Chrome.
3. In Chrome, open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked** and choose the `extension` folder.
4. Click the Telecue icon. The first time, Windows may ask whether Python can use the network. Allow it on private networks, or the TV cannot fetch the video from your PC.

To update, pull the new code, run `host\install.ps1` again and press the reload button on the extension card. To remove everything, run `host\uninstall.ps1`.

## Use

- **From a page:** open a video, click the Telecue icon and press *Now*, *Next* or *End*.
- **From a link:** right-click any link to a video and pick *Telecue > Play next* (or *Play now*, *Add to end*).
- **A page with its own player:** if yt-dlp does not know the site, Telecue looks inside the page for the stream its player loaded. Start the video on the page first, then press *Now*: many players load the stream only when you press play. When the player comes from another site, Chrome asks once whether Telecue may read that site; say yes and the same click goes on. You do not need to right-click the player itself: the popup, the menu on any empty spot of the page and the shortcut all work.
- **A YouTube mix:** open a video from the mix and add it. Leave "With the rest of the playlist / mix" checked to queue the rest too, or uncheck it to add only that video.
- **During playback:** the popup shows what plays now, the time, the quality and the queue. Click a queue item to jump to it.
- **Side panel:** click the panel button at the top of the popup, or right-click a page and pick *Telecue > Open the player in the side panel*. In the settings you can make the toolbar button open the side panel every time.
- **Settings:** the button at the top right of the player. They open in place of the player; Esc goes back.

The TV keeps playing if you close the popup. If you quit Chrome, the video that is playing finishes and the queue stops.

## How it works

```mermaid
flowchart LR
    ext["Chrome extension<br/>(popup, menu, YouTube tab)"] -- "native messaging" --> host["Telecue host<br/>(Python, on your PC)"]
    host -- "yt-dlp finds the streams" --> site["YouTube or other site"]
    host -- "Cast protocol: load, play, seek" --> tv["Chromecast / Google TV"]
    tv -- "fetches the video over your LAN" --> host
    host -- "relays bytes as they are" --> site
```

The extension is the interface. The work happens in a small Python program, the host, that Chrome starts when needed and that stops after some idle minutes. Chrome extensions cannot run yt-dlp or talk to a TV directly, which is why there are two parts.

For each video the host asks yt-dlp for the separate video and audio streams, picks the best ones your TV can play, and tells the TV to load a short DASH manifest that points back to the PC. YouTube only lets youtube.com pages read its streams from another website, and the TV's player needs that, so the host relays the bytes on your local network. It does not decode or re-encode anything, and it fetches ahead so the TV starts fast.

## Privacy and security

- No Telecue account, no servers of mine, no analytics. The only outside requests are to the video site, to SponsorBlock (only the first 4 characters of a hash of the video ID, never the ID itself) and to PyPI when yt-dlp updates itself.
- The relay listens on your LAN address on a random port. It answers only the TV's IP, and only for links that carry a random token for the current video.
- At install the extension asks for access to youtube.com only. It reads the playlist panel of a YouTube tab only when you add that same playlist.
- On other sites it reads only the tab you used Telecue on, and only the addresses of its videos, the stream playlists it loaded and the frames it embeds. A frame from another site is read only after Chrome has asked you about that site and you said yes. You can take that back on the extension's details page in `chrome://extensions`.
- "Use my YouTube sign-in" is off by default. When you turn it on, Chrome asks you for access to cookies. The host then asks the extension for your YouTube cookies only when YouTube refuses a video without a sign-in, keeps them in memory for that lookup and sends them to youtube.com only. They are not written to disk or to the log, and the TV never gets them. YouTube can limit accounts used by tools like yt-dlp, so leave it off if you do not need it.
- Logs stay in `%LOCALAPPDATA%\Telecue\logs`, and stream addresses are masked there, because YouTube puts your public IP into them.
- yt-dlp updates come from PyPI as wheels only (no build scripts run), and yt-dlp plugins are switched off, so a file dropped into a plugin folder is not loaded.
- Cast itself has no pairing or passwords. Anything on your network that answers as a Cast device can show up in the list, and if you pick it, it gets the video titles and stream links. Use Telecue on a home network you trust, not on public Wi-Fi.

## Limits

- YouTube adds a wait of a few seconds before some videos (the time a pre-roll ad would take), so the first video can take about 10 seconds to start. Videos later in the queue are prepared in advance and start in a couple of seconds.
- Stereo audio only. Some TVs refuse 5.1 AAC from the Cast player.
- Live streams and DRM-protected video (Netflix and the like) are not supported.
- If yt-dlp breaks because a site changed, wait for its next release. The host updates yt-dlp by itself when "Keep yt-dlp up to date" is on.
- No Mac or Linux installer yet. The host is plain Python and should run there; the missing part is registering it with Chrome. Pull requests are welcome.

## FAQ

**How do I cast YouTube to my TV in 4K without the YouTube app on the TV?**
Add the video with Telecue. The TV plays the stream directly, so the TV's YouTube app and its suggestions are not involved.

**Is this the same as Chrome's "Cast tab"?**
No. Tab casting records your screen and sends a compressed copy, which loses quality and lags. Telecue sends the video file itself.

**Can I build a queue for Chromecast from several sites?**
Yes. Add videos from any supported site in any order; they play one after another.

**Do I need a script for my TV model?**
No. Every Chromecast and Google TV device has the same default media player, and Telecue uses only that.

**Does it skip sponsors?**
Yes, with SponsorBlock. Pick the categories in the settings.

**Does it work in Edge, Brave or Firefox?**
Only Chrome for now. Edge and Brave look for helper programs in other places, so they will not find the host without changes to the installer. Firefox is not supported.

**YouTube says "Sign in to confirm you're not a bot". What now?**

YouTube does this to an internet address it finds suspicious, often a VPN, or after many videos in a row. It usually passes by itself. If you use a VPN, try without it.

Until it passes, Telecue plays YouTube videos the way YouTube's embedded player on other sites does. That needs no sign-in, but the picture is 1080p H.264 at most, and a video whose owner forbids embedding may play in 360p only, or not at all. Every half hour Telecue tries the usual way again, so 4K comes back by itself. If a video still asks for a sign-in, turn on "Use my YouTube sign-in" in the settings: Telecue uses it only when nothing else worked.

## Development

```text
extension/   Chrome extension (Manifest V3, plain JavaScript, no build step)
host/        Python host: queue, yt-dlp, LAN relay, Cast control
tools/       hostctl.py drives the host without Chrome; screenshots.py renders the README pictures
docs/        Images
```

Run the tests:

```powershell
# host (from the host folder)
python -m pip install -e ".[test]"
python -m pytest -q

# extension (from the extension folder)
node --test
```

`host\install.ps1 -Dev` installs the host in editable mode, so it runs your working copy.

## License

MIT. See [LICENSE](LICENSE).

Telecue is not affiliated with Google, YouTube or the yt-dlp project. Chromecast and Google TV are trademarks of Google LLC.
