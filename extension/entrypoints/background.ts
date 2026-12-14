import { defineBackground } from 'wxt/utils/define-background';
import { browser } from 'wxt/browser';
import type { CaptureState, PageStatus, PopupRequest, SegmentMessage } from '@/utils/protocol';

const DEFAULT_API = 'http://127.0.0.1:8000';
const QUALITY = 'hd2160';

type Stored = { apiBase: string; capture: { id: string; tabId: number } | null };

const live = { sent: 0, failed: 0, error: '', page: null as PageStatus | null };
let queue: Promise<void> = Promise.resolve();

async function load(): Promise<Stored> {
  const stored = await browser.storage.local.get(['apiBase', 'capture']);
  return {
    apiBase: (stored.apiBase as string) || DEFAULT_API,
    capture: (stored.capture as Stored['capture']) ?? null,
  };
}

async function api<T>(base: string, path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${base}${path}`, init);
  if (!response.ok) {
    const text = await response.text().catch(() => '');
    let detail = text;
    try {
      detail = JSON.parse(text).detail ?? text;
    } catch {
      detail = text;
    }
    throw new Error(String(detail).slice(0, 200) || `HTTP ${response.status}`);
  }
  return response.json() as Promise<T>;
}

function fromBase64(text: string): Uint8Array {
  const binary = atob(text);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

async function sendSegment(message: SegmentMessage) {
  const { apiBase, capture } = await load();
  if (!capture) return;
  const query = new URLSearchParams({ track: message.track, kind: message.kind, mime: message.mime });
  try {
    await api(apiBase, `/api/capture/${capture.id}/segment?${query}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: fromBase64(message.data) as unknown as BodyInit,
    });
    live.sent += 1;
    live.error = '';
  } catch (error) {
    live.failed += 1;
    live.error = error instanceof Error ? error.message : 'upload failed';
  }
}

async function snapshot(): Promise<CaptureState> {
  const { apiBase, capture } = await load();
  let appOk = false;
  let defaults: CaptureState['defaults'] = null;
  let session: unknown = null;
  try {
    await api(apiBase, '/api/capture/ping');
    appOk = true;
    defaults = await api(apiBase, '/api/capture/defaults');
    if (capture) {
      const list = await api<{ sessions: Array<{ id: string }> }>(apiBase, '/api/capture');
      session = list.sessions.find((s) => s.id === capture.id) ?? null;
    }
  } catch {
    appOk = false;
  }
  return { apiBase, appOk, defaults, capture, page: live.page, sent: live.sent, failed: live.failed, error: live.error, session };
}

async function start(tabId: number) {
  const { apiBase } = await load();
  const tab = await browser.tabs.get(tabId);
  const session = await api<{ id: string }>(apiBase, '/api/capture/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url: tab.url ?? '', title: tab.title ?? '' }),
  });
  live.sent = 0;
  live.failed = 0;
  live.error = '';
  await browser.storage.local.set({ capture: { id: session.id, tabId } });
  await browser.tabs.sendMessage(tabId, { type: 'control', active: true, quality: QUALITY });
}

async function stop() {
  const { apiBase, capture } = await load();
  if (!capture) return;
  await browser.tabs.sendMessage(capture.tabId, { type: 'control', active: false, quality: QUALITY }).catch(() => undefined);
  await queue.catch(() => undefined);
  await api(apiBase, `/api/capture/${capture.id}/stop`, { method: 'POST' }).catch(() => undefined);
  await browser.storage.local.set({ capture: null });
}

export default defineBackground(() => {
  browser.runtime.onMessage.addListener((message: unknown, sender, sendResponse) => {
    const typed = message as SegmentMessage | PopupRequest | { type: 'page-status'; status: PageStatus };
    if (typed.type === 'segment') {
      load().then(({ capture }) => {
        if (capture && sender.tab?.id === capture.tabId) {
          queue = queue.then(() => sendSegment(typed));
        }
      });
      return false;
    }
    if (typed.type === 'page-status') {
      live.page = typed.status;
      return false;
    }
    const run = async () => {
      if (typed.type === 'set-api') {
        await browser.storage.local.set({ apiBase: typed.apiBase.replace(/\/+$/, '') || DEFAULT_API });
      } else if (typed.type === 'start') {
        await start(typed.tabId);
      } else if (typed.type === 'stop') {
        await stop();
      }
      return snapshot();
    };
    run()
      .then(sendResponse)
      .catch((error: unknown) => {
        live.error = error instanceof Error ? error.message : 'failed';
        snapshot().then(sendResponse);
      });
    return true;
  });

  browser.tabs.onRemoved.addListener((tabId) => {
    load().then(({ capture }) => {
      if (capture && capture.tabId === tabId) void stop();
    });
  });
});
