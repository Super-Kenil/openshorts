# OpenShorts Capture

Browser extension that records the YouTube live you are watching in the quality the player plays (including 1440p and 4K, which the downloader cannot reach) and sends it to the local OpenShorts app, which saves it in parts.

## Build and install

```bash
cd extension
bun install
bun run build
```

Chrome or Edge: open `chrome://extensions`, turn on Developer mode, press "Load unpacked" and pick `extension/.output/chrome-mv3`.

## Use

1. Start OpenShorts (`start-openshorts.cmd`) and set the save folder and part length on the Live Recorder page.
2. Open the live on YouTube and choose 2160p in the player's quality menu. Reload the tab once after installing the extension.
3. Click the extension, press "Start recording this tab". Keep the tab open until it is done.

## How it works

A script in the page watches the video pieces the player hands to the browser (`SourceBuffer.appendBuffer`) and passes copies to the extension, which posts them to `/api/capture` on the app. The app writes them as parts of the chosen length and joins video and audio with ffmpeg without re-encoding.

If the player switches quality in the middle, a new part starts. The extension asks the player for 2160p every few seconds, but YouTube may ignore that; pick it by hand if the popup shows a lower height.
