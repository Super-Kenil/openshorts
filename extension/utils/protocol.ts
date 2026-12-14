export const CHANNEL = 'openshorts-capture';

export type TrackKind = 'video' | 'audio';

export type SegmentKind = 'init' | 'media';

export function trackOf(mime: string): TrackKind | null {
  const lower = mime.toLowerCase();
  if (lower.startsWith('video/')) return 'video';
  if (lower.startsWith('audio/')) return 'audio';
  return null;
}

export function segmentKind(bytes: Uint8Array): SegmentKind {
  if (bytes.length >= 4 && bytes[0] === 0x1a && bytes[1] === 0x45 && bytes[2] === 0xdf && bytes[3] === 0xa3) {
    return 'init';
  }
  if (bytes.length >= 8) {
    const box = String.fromCharCode(...bytes.subarray(4, 8));
    if (box === 'ftyp' || box === 'moov') return 'init';
  }
  return 'media';
}

export type PageStatus = {
  quality: string;
  width: number;
  height: number;
  paused: boolean;
  live: boolean;
};

export type PageToBridge =
  | { channel: typeof CHANNEL; type: 'segment'; track: TrackKind; mime: string; kind: SegmentKind; buffer: ArrayBuffer }
  | { channel: typeof CHANNEL; type: 'status'; status: PageStatus };

export type BridgeToPage = { channel: typeof CHANNEL; type: 'control'; active: boolean; quality: string };

export type SegmentMessage = {
  type: 'segment';
  track: TrackKind;
  mime: string;
  kind: SegmentKind;
  data: string;
};

export type TabControl = { type: 'control'; active: boolean; quality: string };

export type PopupRequest =
  | { type: 'status' }
  | { type: 'start'; tabId: number }
  | { type: 'stop' }
  | { type: 'set-api'; apiBase: string };

export type CaptureState = {
  apiBase: string;
  appOk: boolean;
  defaults: { save_dir: string; chunk_minutes: number } | null;
  capture: { id: string; tabId: number } | null;
  page: PageStatus | null;
  sent: number;
  failed: number;
  error: string;
  session: unknown;
};
