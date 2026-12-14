import { browser } from 'wxt/browser';
import type { CaptureState, PopupRequest } from '@/utils/protocol';
import './style.css';

type SessionView = {
  state: string;
  receivedBytes: number;
  seconds: number;
  parts: Array<{ index: number; status: string }>;
  tracks: Record<string, string>;
};

const el = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

const app = el<HTMLParagraphElement>('app');
const folder = el<HTMLParagraphElement>('folder');
const tabLine = el<HTMLParagraphElement>('tab');
const toggle = el<HTMLButtonElement>('toggle');
const stats = el<HTMLElement>('stats');
const errorLine = el<HTMLParagraphElement>('error');
const apiInput = el<HTMLInputElement>('api');

const send = (request: PopupRequest) => browser.runtime.sendMessage(request) as Promise<CaptureState>;

const fmtTime = (seconds: number) => {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
};

const row = (label: string, value: string) => `<dt>${label}</dt><dd>${value}</dd>`;

let currentTab: { id?: number; url?: string; title?: string } = {};
let state: CaptureState | null = null;

function render(next: CaptureState) {
  state = next;
  apiInput.value = next.apiBase;
  app.textContent = next.appOk ? 'Connected to OpenShorts' : 'OpenShorts is not running at this address';
  app.className = next.appOk ? 'row ok' : 'row error';
  folder.textContent = next.defaults
    ? `Saving to ${next.defaults.save_dir || '(choose a folder on the Live Recorder page)'} · parts of ${next.defaults.chunk_minutes} min`
    : '';
  const isYoutube = /(^|\.)youtube\.com$/.test(new URL(currentTab.url || 'about:blank').hostname);
  const recordingHere = !!next.capture && next.capture.tabId === currentTab.id;
  tabLine.textContent = isYoutube ? (currentTab.title ?? '') : 'Open a YouTube live in this tab first';
  toggle.disabled = !next.appOk || (!recordingHere && (!isYoutube || !!next.capture));
  toggle.textContent = recordingHere ? 'Stop recording' : next.capture ? 'Recording another tab' : 'Start recording this tab';
  toggle.className = recordingHere ? 'stop' : '';

  const session = next.session as SessionView | null;
  const rows: string[] = [];
  if (next.capture) {
    rows.push(row('State', session?.state ?? 'starting'));
    if (next.page) rows.push(row('Playing', next.page.height ? `${next.page.width}×${next.page.height} (${next.page.quality})` : '—'));
    if (session) {
      rows.push(row('Recorded', fmtTime(session.seconds)));
      rows.push(row('Received', `${(session.receivedBytes / 1e6).toFixed(0)} MB`));
      rows.push(row('Parts', String(session.parts.length)));
      rows.push(row('Tracks', Object.values(session.tracks).join(' + ') || '—'));
    }
    rows.push(row('Sent / failed', `${next.sent} / ${next.failed}`));
  }
  stats.innerHTML = rows.join('');
  errorLine.textContent = next.error;
}

async function refresh() {
  render(await send({ type: 'status' }));
}

toggle.addEventListener('click', async () => {
  if (!state) return;
  toggle.disabled = true;
  const recordingHere = !!state.capture && state.capture.tabId === currentTab.id;
  render(await send(recordingHere ? { type: 'stop' } : { type: 'start', tabId: currentTab.id ?? 0 }));
});

el<HTMLButtonElement>('save-api').addEventListener('click', async () => {
  render(await send({ type: 'set-api', apiBase: apiInput.value.trim() }));
});

(async () => {
  const [tab] = await browser.tabs.query({ active: true, currentWindow: true });
  currentTab = { id: tab?.id, url: tab?.url, title: tab?.title };
  await refresh();
  setInterval(refresh, 2000);
})();
