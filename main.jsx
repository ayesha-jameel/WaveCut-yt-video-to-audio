import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import './styles.css';

const FORMATS = ['mp3', 'm4a', 'wav', 'opus'];
const PRESETS = { 320: 'High', 192: 'Standard', 128: 'Compact' };

function validLink(value) {
  try {
    const url = new URL(value.trim());
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.port) return false;
    let id;
    if (url.hostname === 'youtu.be') {
      id = url.pathname.match(/^\/([^/]+)\/?$/)?.[1];
    } else if (['youtube.com', 'www.youtube.com', 'm.youtube.com'].includes(url.hostname)) {
      id = url.pathname === '/watch' ? url.searchParams.get('v') : url.pathname.match(/^\/shorts\/([^/]+)\/?$/)?.[1];
    }
    return /^[A-Za-z0-9_-]{11}$/.test(id || '');
  } catch {
    return false;
  }
}

function clock(seconds) {
  const total = Math.floor(seconds);
  return [Math.floor(total / 3600), Math.floor(total / 60) % 60, total % 60]
    .slice(total >= 3600 ? 0 : 1).map((part) => String(part).padStart(2, '0')).join(':');
}

function trimSeconds(text) {
  if (!/^\d{1,4}(?::[0-5]\d){1,2}$/.test(text.trim())) return NaN;
  return text.trim().split(':').reduce((total, part) => total * 60 + Number(part), 0);
}

async function api(path, payload) {
  const response = await fetch(path, payload ? {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  } : { cache: 'no-store' });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not reach the converter. Check that the backend is running.');
  return data;
}

function App() {
  const [url, setUrl] = useState('');
  const [metadata, setMetadata] = useState(null);
  const [format, setFormat] = useState('mp3');
  const [bitrate, setBitrate] = useState(192);
  const [trim, setTrim] = useState(false);
  const [start, setStart] = useState('00:00');
  const [end, setEnd] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [progress, setProgress] = useState(null);
  const [download, setDownload] = useState('');
  const valid = validLink(url);

  function updateLink(value) {
    setUrl(value);
    setMetadata(null);
    setMessage('');
    setError('');
    setProgress(null);
    setDownload('');
  }

  async function paste() {
    try {
      updateLink(await navigator.clipboard.readText());
    } catch {
      setError('Clipboard access is unavailable. Paste directly into the link field.');
      document.querySelector('#video-url').focus();
    }
  }

  async function preview(event) {
    event.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setMetadata(null);
    setError('');
    setDownload('');
    setProgress(null);
    setMessage('Loading video details…');
    try {
      const video = await api('/api/preview', { url: url.trim() });
      setMetadata(video);
      setStart('00:00');
      setEnd(clock(video.duration));
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
      setMessage('');
    }
  }

  async function convert(event) {
    event.preventDefault();
    if (!metadata || busy) return;
    setError('');
    setDownload('');
    const settings = { url: url.trim(), format, bitrate };
    if (trim) {
      settings.start = trimSeconds(start);
      settings.end = trimSeconds(end);
      if (!Number.isFinite(settings.start) || !Number.isFinite(settings.end) ||
          settings.start >= settings.end || settings.end > metadata.duration) {
        setError('Enter trim times in MM:SS or HH:MM:SS, within the video’s duration.');
        return;
      }
    }
    setBusy(true);
    setProgress(null);
    setMessage('Fetching audio…');
    try {
      const { id } = await api('/api/jobs', settings);
      const jobPath = '/api/jobs/' + id;
      while (true) {
        const job = await api(jobPath);
        if (job.status === 'error') throw new Error(job.error);
        if (job.status === 'ready') {
          const path = jobPath + '/download';
          setDownload(path);
          setProgress(100);
          setMessage('Audio ready. Your download should start automatically.');
          const link = document.createElement('a');
          link.href = path;
          link.download = '';
          document.body.append(link);
          link.click();
          link.remove();
          break;
        }
        setProgress(job.progress);
        setMessage(job.status === 'converting' ? 'Converting audio…' : 'Fetching audio…');
        await new Promise((resolve) => setTimeout(resolve, 750));
      }
    } catch (failure) {
      setError(failure.message);
      setMessage('');
      setProgress(null);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto w-full max-w-3xl px-5 pb-14 sm:px-8">
      <header className="flex items-center gap-3 border-b border-white/10 py-6">
        <span className="brand-mark" aria-hidden="true">▂▅▇▃</span>
        <span className="text-lg font-bold tracking-tight">Wavecut</span>
      </header>
      <section className="pb-8 pt-12 sm:pt-18">
        <h1 className="text-5xl font-bold leading-[.95] tracking-[-.07em] sm:text-7xl">YouTube to <span className="accent">audio.</span></h1>
        <p className="mt-4 text-base text-neutral-400 sm:text-lg">Extract audio from a YouTube video or Short.</p>
      </section>
      <div className="panel rounded-3xl p-5 sm:p-8">
        <form onSubmit={preview}>
          <label className="mb-2 block font-semibold" htmlFor="video-url">YouTube link</label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <input id="video-url" className="control min-w-0 flex-1" type="url" inputMode="url"
              placeholder="https://youtu.be/…" maxLength={2048} value={url}
              onChange={(event) => updateLink(event.target.value)} disabled={busy} required
              aria-invalid={Boolean(url && !valid)} aria-describedby="link-hint" />
            <button className="secondary" type="button" onClick={paste} disabled={busy}>Paste from clipboard</button>
            <button className="primary" type="submit" disabled={!valid || busy}>Preview</button>
          </div>
          <p id="link-hint" className={'mt-3 text-sm ' + (url && !valid ? 'text-rose-300' : 'text-neutral-400')}>
            {url && !valid ? 'Enter a valid YouTube video or Shorts link.' : 'Supports youtube.com, youtu.be, and YouTube Shorts.'}
          </p>
        </form>

        {metadata && <div className="mt-7 border-t border-white/10 pt-6">
          <article className="flex items-center gap-4 rounded-2xl bg-black/25 p-3 sm:gap-5">
            <div className="relative shrink-0">
              <img className="aspect-video w-28 rounded-lg object-cover sm:w-40" src={metadata.thumbnail} alt="" referrerPolicy="no-referrer" />
              <span className="absolute bottom-1 right-1 rounded bg-black/80 px-1.5 text-sm tabular-nums">{clock(metadata.duration)}</span>
            </div>
            <div className="min-w-0">
              <h2 className="break-words font-semibold sm:text-lg">{metadata.title}</h2>
              <p className="mt-1 break-words text-sm text-neutral-400">{metadata.channel}</p>
            </div>
          </article>

          <form className="mt-6 space-y-5" onSubmit={convert}>
            <fieldset disabled={busy} className="space-y-5">
              <legend className="sr-only">Audio settings</legend>
              <fieldset>
                <legend className="mb-2 font-semibold">Format</legend>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  {FORMATS.map((item) => <label key={item} className="choice">
                    <input className="sr-only" type="radio" name="format" checked={item === format} onChange={() => setFormat(item)} />
                    {item.toUpperCase()}
                  </label>)}
                </div>
              </fieldset>
              {format === 'wav'
                ? <p className="text-sm text-neutral-400">WAV uses uncompressed 16-bit PCM. Bitrate presets apply to compressed formats.</p>
                : <div>
                    <label className="mb-2 block font-semibold" htmlFor="quality">Bitrate</label>
                    <select className="control w-full" id="quality" value={bitrate} onChange={(event) => setBitrate(Number(event.target.value))}>
                      {[320, 192, 128].map((rate) => <option value={rate} key={rate}>{PRESETS[rate]} · {rate} kbps</option>)}
                    </select>
                  </div>}
              <label className="flex items-center gap-3 font-semibold">
                <input className="size-4 accent-lime-300" type="checkbox" checked={trim} onChange={(event) => setTrim(event.target.checked)} /> Trim audio
              </label>
              {trim && <div className="grid grid-cols-2 gap-3">
                <label className="text-sm">Start time<input className="control mt-2 w-full" value={start} onChange={(event) => setStart(event.target.value)} placeholder="00:15" required /></label>
                <label className="text-sm">End time<input className="control mt-2 w-full" value={end} onChange={(event) => setEnd(event.target.value)} placeholder="01:45" required /></label>
              </div>}
            </fieldset>
            <button className="primary w-full" type="submit" disabled={busy}>Convert to {format.toUpperCase()}</button>
          </form>
        </div>}

        <div role="status" aria-live="polite">
          {message && <p className="mt-5 text-sm text-neutral-300">{message}{progress !== null && busy ? ' ' + progress + '%' : ''}</p>}
        </div>
        {busy && metadata && <progress className="mt-2 w-full" max="100" value={progress ?? undefined} aria-label="Audio conversion progress" />}
        {error && <p className="mt-4 rounded-xl bg-rose-950/50 p-3 text-sm text-rose-200" role="alert">{error}</p>}
        {download && <a className="mt-3 inline-block rounded text-sm font-semibold text-lime-300 underline underline-offset-4" href={download} download>If the download was blocked, download once here</a>}
      </div>
      <footer className="mt-5 text-sm text-neutral-400">Use videos you have permission to download.</footer>
    </main>
  );
}

createRoot(document.getElementById('root')).render(<App />);
