import { defineContentScript } from 'wxt/utils/define-content-script';
import {
  CHANNEL,
  segmentKind,
  trackOf,
  type BridgeToPage,
  type PageToBridge,
  type SegmentKind,
  type TrackKind,
} from '@/utils/protocol';

type Entry = { track: TrackKind; mime: string; init: Uint8Array | null };

export default defineContentScript({
  matches: ['*://*.youtube.com/*'],
  runAt: 'document_start',
  world: 'MAIN',
  main() {
    const entries = new WeakMap<SourceBuffer, Entry>();
    const alive = new Set<WeakRef<SourceBuffer>>();
    let active = false;
    let quality = 'hd2160';

    const post = (message: PageToBridge, transfer: Transferable[] = []) => {
      window.postMessage(message, '*', transfer);
    };

    const copyBytes = (data: BufferSource): Uint8Array => {
      if (data instanceof ArrayBuffer) return new Uint8Array(data.slice(0));
      const view = data as ArrayBufferView;
      return new Uint8Array(view.buffer.slice(view.byteOffset, view.byteOffset + view.byteLength));
    };

    const send = (entry: Entry, bytes: Uint8Array, kind: SegmentKind) => {
      const buffer = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer;
      post({ channel: CHANNEL, type: 'segment', track: entry.track, mime: entry.mime, kind, buffer }, [buffer]);
    };

    const originalAdd = MediaSource.prototype.addSourceBuffer;
    MediaSource.prototype.addSourceBuffer = function (this: MediaSource, mime: string) {
      const buffer = originalAdd.call(this, mime);
      const track = trackOf(mime);
      if (track) {
        entries.set(buffer, { track, mime, init: null });
        alive.add(new WeakRef(buffer));
      }
      return buffer;
    };

    const originalAppend = SourceBuffer.prototype.appendBuffer;
    SourceBuffer.prototype.appendBuffer = function (this: SourceBuffer, data: BufferSource) {
      try {
        const entry = entries.get(this);
        if (entry) {
          const bytes = copyBytes(data);
          const kind = segmentKind(bytes);
          if (kind === 'init') entry.init = bytes;
          if (active) send(entry, bytes, kind);
        }
      } catch {
      }
      return originalAppend.call(this, data);
    };

    const player = () => document.getElementById('movie_player') as
      | (HTMLElement & {
          setPlaybackQualityRange?: (min: string, max: string) => void;
          setPlaybackQuality?: (value: string) => void;
          getPlaybackQuality?: () => string;
        })
      | null;

    const reportStatus = () => {
      const video = document.querySelector('video');
      const p = player();
      post({
        channel: CHANNEL,
        type: 'status',
        status: {
          quality: p?.getPlaybackQuality?.() ?? '',
          width: video?.videoWidth ?? 0,
          height: video?.videoHeight ?? 0,
          paused: video?.paused ?? true,
          live: !!document.querySelector('.ytp-live-badge:not([disabled])'),
        },
      });
    };

    const forceQuality = () => {
      const p = player();
      try {
        p?.setPlaybackQualityRange?.(quality, quality);
        p?.setPlaybackQuality?.(quality);
      } catch {
      }
    };

    const replayInits = () => {
      for (const ref of alive) {
        const buffer = ref.deref();
        const entry = buffer ? entries.get(buffer) : undefined;
        if (!buffer || !entry) {
          alive.delete(ref);
        } else if (entry.init) {
          send(entry, entry.init.slice(), 'init');
        }
      }
    };

    let timer: ReturnType<typeof setInterval> | null = null;
    window.addEventListener('message', (event) => {
      const data = event.data as BridgeToPage | undefined;
      if (event.source !== window || !data || data.channel !== CHANNEL || data.type !== 'control') return;
      active = data.active;
      quality = data.quality || quality;
      if (timer) clearInterval(timer);
      timer = null;
      if (active) {
        replayInits();
        forceQuality();
        reportStatus();
        timer = setInterval(() => {
          forceQuality();
          reportStatus();
        }, 3000);
      }
    });
  },
});
