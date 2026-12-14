import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Captions, Upload, Loader2, Download, RotateCcw, Square, Trash2, AlertTriangle, FileText, Film } from 'lucide-react';
import { apiJson, getToken } from '../lib/api';
import { getApiUrl } from '../config';
import { useServerSetting } from '../lib/serverSettings';
import { DEFAULT_CAPTION_STYLE } from '../lib/captionLooks';
import CaptionStudio from './CaptionStudio';

const LANGS = [['gu', 'Gujarati'], ['hi', 'Hindi'], ['en', 'English'], ['auto', 'Auto-detect']];
const LANG_NAME = Object.fromEntries(LANGS);
const SAMPLES = {
  gu: 'આજે આપણે એક ખૂબ જ મહત્વની વાત કરવાના છીએ',
  hi: 'आज हम एक बहुत ज़रूरी बात करने वाले हैं',
};
const STAGE_TEXT = {
  waiting: 'waiting in line',
  starting: 'starting',
  transcribing: 'transcribing',
  writing: 'writing subtitles',
  burning: 'burning subtitles into the video',
  done: 'done',
};
const EXTS = ['.mp4', '.mov', '.mkv', '.webm', '.m4v', '.avi'];
const ACTIVE = ['queued', 'running'];

const errText = (e, fallback) => (typeof e?.detail === 'string' && e.detail) || fallback;

const fmtDuration = (secs) => {
  const s = Math.max(0, Math.round(secs || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h ? `${h}h ${String(m).padStart(2, '0')}m` : `${m}m ${String(s % 60).padStart(2, '0')}s`;
};

const fmtSize = (bytes) => (bytes >= 1e9 ? `${(bytes / 1e9).toFixed(2)} GB` : `${Math.max(1, Math.round(bytes / 1e6))} MB`);

const fileUrl = (job, kind, download) => getApiUrl(
  `/api/subtitle-studio/${job.id}/file/${kind}?v=${Math.round(job.finished || 0)}${download ? '&download=1' : ''}`,
);

function JobCard({ job, onAct, busy }) {
  const active = ACTIVE.includes(job.state);
  const stage = STAGE_TEXT[job.stage] || job.stage;
  const meta = [
    LANG_NAME[job.language] || job.language,
    job.language === 'auto' && job.detected ? `heard ${job.detected}` : '',
    job.duration ? fmtDuration(job.duration) : '',
    job.words ? `${job.words} words` : '',
  ].filter(Boolean).join(' · ');
  return (
    <div className="card p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className={`eyebrow ${job.state === 'done' ? 'text-ok' : job.state === 'error' ? 'text-danger' : job.state === 'cancelled' ? 'text-warn' : ''}`}>
            {active && <Loader2 size={11} className="inline mr-1.5 animate-spin align-middle" />}
            {active ? stage : job.state}
            {active && job.progress != null ? ` · ${job.progress}%` : ''}
          </p>
          <p className="text-ink text-sm truncate flex items-center gap-1.5"><Film size={13} className="shrink-0" /> {job.name}</p>
          {meta && <p className="text-muted text-[11px] mt-0.5">{meta}</p>}
        </div>
        <div className="flex flex-wrap gap-2">
          {active ? (
            <button className="btn-ghost px-3 py-1.5 text-xs" onClick={() => onAct(job, 'cancel')} disabled={!!busy}>
              {busy === `${job.id}cancel` ? <Loader2 size={13} className="animate-spin" /> : <Square size={13} />} stop
            </button>
          ) : (
            <>
              <button className="btn-ghost px-3 py-1.5 text-xs" onClick={() => onAct(job, 'run')} disabled={!!busy}
                title="Burns the subtitles again with the look set above. The saved transcript is reused, so it is quick.">
                {busy === `${job.id}run` ? <Loader2 size={13} className="animate-spin" /> : <RotateCcw size={13} />}
                {job.state === 'done' ? 'apply current look' : 'run again'}
              </button>
              <button className="btn-ghost px-3 py-1.5 text-xs" onClick={() => onAct(job, 'delete')} disabled={!!busy}>
                {busy === `${job.id}delete` ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />} delete
              </button>
            </>
          )}
        </div>
      </div>

      {active && job.stage === 'transcribing' && job.progress != null && (
        <div className="h-1.5 w-full rounded-full bg-rule overflow-hidden">
          <div className="h-full bg-[color:var(--color-accent)] transition-all" style={{ width: `${job.progress}%` }} />
        </div>
      )}

      {job.error && job.state !== 'done' && (
        <p className={`text-sm flex items-start gap-2 ${job.state === 'cancelled' ? 'text-muted' : 'text-warn'}`}>
          <AlertTriangle size={14} className="mt-0.5 shrink-0" /> {job.error}
        </p>
      )}

      {job.hasVideo && (
        <video key={job.finished} controls preload="metadata" src={fileUrl(job, 'video')}
          className="w-full max-h-[460px] rounded-card border border-rule2 bg-black" />
      )}

      {(job.hasVideo || job.hasSrt) && (
        <div className="flex flex-wrap gap-2">
          {job.hasVideo && (
            <a className="btn-primary px-3 py-1.5 text-xs" href={fileUrl(job, 'video', true)}>
              <Download size={13} /> video with subtitles
            </a>
          )}
          {job.hasSrt && (
            <a className="btn-ghost px-3 py-1.5 text-xs" href={fileUrl(job, 'srt', true)}>
              <FileText size={13} /> .srt file
            </a>
          )}
        </div>
      )}

      {(job.log || []).length > 0 && (
        <details className="text-[11px] text-muted">
          <summary className="cursor-pointer select-none">log</summary>
          <pre className="mt-1 whitespace-pre-wrap max-h-40 overflow-y-auto custom-scrollbar font-mono">{job.log.slice(-12).join('\n')}</pre>
        </details>
      )}
    </div>
  );
}

export default function SubtitleStudioTab() {
  const [language, setLanguage] = useServerSetting('subtitle_studio_language', 'gu');
  const [style, setStyle, styleReady] = useServerSetting('subtitle_studio_style', DEFAULT_CAPTION_STYLE);
  const [file, setFile] = useState(null);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadPct, setUploadPct] = useState(0);
  const [error, setError] = useState('');
  const [jobs, setJobs] = useState([]);
  const [model, setModel] = useState('');
  const [busy, setBusy] = useState('');
  const inputRef = useRef(null);

  const refresh = useCallback(() => apiJson('/api/subtitle-studio')
    .then((d) => { setJobs(d.jobs || []); setModel(d.model || ''); })
    .catch(() => {}), []);

  useEffect(() => { refresh(); }, [refresh]);

  const anyActive = jobs.some((j) => ACTIVE.includes(j.state));
  useEffect(() => {
    if (!anyActive) return undefined;
    const t = setInterval(refresh, 2000);
    return () => clearInterval(t);
  }, [anyActive, refresh]);

  const pick = (f) => {
    if (!f) return;
    const ext = `.${(f.name.split('.').pop() || '').toLowerCase()}`;
    if (!EXTS.includes(ext)) {
      setError(`Pick a video file (${EXTS.join(', ')}).`);
      return;
    }
    setError('');
    setFile(f);
  };

  const submit = (e) => {
    e.preventDefault();
    if (!file || uploading) return;
    const form = new FormData();
    form.append('file', file);
    form.append('language', language);
    form.append('caption_style', JSON.stringify(style));
    const xhr = new XMLHttpRequest();
    xhr.open('POST', getApiUrl('/api/subtitle-studio'));
    const token = getToken();
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`);
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable) setUploadPct(Math.round((ev.loaded / ev.total) * 100));
    };
    xhr.onload = () => {
      setUploading(false);
      if (xhr.status >= 200 && xhr.status < 300) {
        setFile(null);
        if (inputRef.current) inputRef.current.value = '';
        refresh();
        return;
      }
      let detail = '';
      try { detail = JSON.parse(xhr.responseText).detail; } catch { /* ignore */ }
      setError(typeof detail === 'string' && detail ? detail : `Upload failed (${xhr.status}).`);
    };
    xhr.onerror = () => {
      setUploading(false);
      setError('Upload failed. Is the app running?');
    };
    setUploading(true);
    setUploadPct(0);
    setError('');
    xhr.send(form);
  };

  const act = async (job, action) => {
    if (action === 'delete' && !window.confirm(`Delete "${job.name}" and its subtitled video?`)) return;
    setBusy(`${job.id}${action}`);
    try {
      if (action === 'delete') {
        await apiJson(`/api/subtitle-studio/${job.id}`, { method: 'DELETE' });
      } else {
        await apiJson(`/api/subtitle-studio/${job.id}/${action}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(action === 'run' ? { caption_style: style } : {}),
        });
      }
      await refresh();
    } catch (err) {
      setError(errText(err, `Could not ${action === 'run' ? 'start it' : action}.`));
    } finally {
      setBusy('');
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <p className="eyebrow">subtitles</p>
        <h1 className="font-display lowercase text-3xl text-ink">subtitle studio</h1>
        <p className="text-muted text-sm mt-1">
          Add subtitles to any video. A local Whisper model{model ? ` (${model})` : ''} writes them on this computer,
          then they are burned in with the look you pick. You also get an .srt file.
        </p>
      </div>

      <form onSubmit={submit} className="card p-4 sm:p-5 space-y-4">
        <div>
          <p className="eyebrow mb-1.5">video</p>
          <label
            onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => { e.preventDefault(); setDragging(false); pick(e.dataTransfer.files?.[0]); }}
            className={`flex flex-col items-center justify-center gap-1.5 rounded-card border border-dashed px-4 py-8 text-center cursor-pointer transition-colors
              ${dragging ? 'border-[color:var(--color-accent)] bg-rule/30' : 'border-rule2 hover:border-[color:var(--color-accent)]'}`}
          >
            <Upload size={20} className="text-brass" />
            {file ? (
              <>
                <span className="text-ink text-sm break-all">{file.name}</span>
                <span className="text-muted text-[11px]">{fmtSize(file.size)} · click to pick another</span>
              </>
            ) : (
              <>
                <span className="text-ink2 text-sm">drop a video here or click to pick one</span>
                <span className="text-muted text-[11px]">{EXTS.join(' ')}</span>
              </>
            )}
            <input ref={inputRef} type="file" accept={EXTS.join(',')} className="hidden"
              onChange={(e) => pick(e.target.files?.[0])} />
          </label>
        </div>

        <div>
          <p className="eyebrow mb-1.5">spoken language</p>
          <div className="flex flex-wrap gap-1.5">
            {LANGS.map(([v, l]) => (
              <button key={v} type="button" onClick={() => setLanguage(v)}
                className={`px-2.5 py-1 rounded-input border text-xs transition-colors
                  ${language === v ? 'border-[color:var(--color-accent)] text-ink' : 'border-rule2 text-muted hover:border-[color:var(--color-accent)]'}`}>
                {l}
              </button>
            ))}
          </div>
          <p className="text-[11px] text-muted mt-1">
            Subtitles are written in the language that is spoken, in its own script.
          </p>
        </div>

        <CaptionStudio
          value={style}
          onChange={setStyle}
          ready={styleReady}
          sampleText={SAMPLES[language]}
          note="Saved for the next video. The picture is drawn by the same renderer that burns the subtitles; size is relative to the video's height. Change the look later and use 'apply current look' on a finished video: it re-burns without transcribing again."
        />

        {error && <p className="text-warn text-sm flex items-center gap-2"><AlertTriangle size={14} /> {error}</p>}

        <button type="submit" className="w-full btn-primary" disabled={!file || uploading}>
          {uploading ? <Loader2 size={16} className="animate-spin" /> : <Captions size={16} />}
          {uploading ? `Uploading… ${uploadPct}%` : 'Add subtitles'}
        </button>
      </form>

      {jobs.length > 0 && (
        <div className="space-y-4">
          <p className="eyebrow">videos</p>
          {jobs.map((j) => <JobCard key={j.id} job={j} onAct={act} busy={busy} />)}
        </div>
      )}
    </div>
  );
}
