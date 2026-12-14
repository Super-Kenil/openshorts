import { defineContentScript } from 'wxt/utils/define-content-script';
import { browser } from 'wxt/browser';
import {
  CHANNEL,
  type BridgeToPage,
  type PageToBridge,
  type SegmentMessage,
  type TabControl,
} from '@/utils/protocol';

const toBase64 = (buffer: ArrayBuffer) =>
  new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1] ?? '');
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(new Blob([buffer]));
  });

export default defineContentScript({
  matches: ['*://*.youtube.com/*'],
  runAt: 'document_start',
  main() {
    let chain = Promise.resolve();

    window.addEventListener('message', (event) => {
      const data = event.data as PageToBridge | undefined;
      if (event.source !== window || !data || data.channel !== CHANNEL) return;
      if (data.type === 'segment') {
        const { track, mime, kind, buffer } = data;
        chain = chain.then(async () => {
          const message: SegmentMessage = { type: 'segment', track, mime, kind, data: await toBase64(buffer) };
          await browser.runtime.sendMessage(message).catch(() => undefined);
        });
      } else if (data.type === 'status') {
        void browser.runtime.sendMessage({ type: 'page-status', status: data.status }).catch(() => undefined);
      }
    });

    browser.runtime.onMessage.addListener((message: TabControl) => {
      if (message?.type !== 'control') return;
      const control: BridgeToPage = {
        channel: CHANNEL,
        type: 'control',
        active: message.active,
        quality: message.quality,
      };
      window.postMessage(control, '*');
    });
  },
});
