import asyncio
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

import caption_style as cstyle
import subtitles

router = APIRouter()

ROOT = os.environ.get("SUBTITLE_STUDIO_DIR", os.path.join("output", ".subtitle_studio"))
STUDIO_MODEL = os.environ.get("SUBTITLE_STUDIO_MODEL", "large-v3-turbo").strip() or "large-v3-turbo"
LANGUAGES = ("gu", "hi", "en", "auto")
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi")
MAX_UPLOAD_BYTES = int(os.environ.get("SUBTITLE_STUDIO_MAX_MB", "8192")) * 1024 * 1024
OUTPUT_VIDEO = "subtitled.mp4"
OUTPUT_SRT = "subtitles.srt"
TRANSCRIPT = "transcript.json"
SRT_MAX_CHARS = 42
SRT_MAX_SECONDS = 5.0
ACTIVE = ("queued", "running")
LOG_LINES = 80
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "[::1]")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_ID = re.compile(r"^[0-9a-f]{32}$")
_PROGRESS = re.compile(r"Transcribing\D*(\d{1,3})%")
_BAD_NAME = re.compile(r'[\x00-\x1f\x7f"\\/:*?<>|]')

_jobs = {}
_procs = {}
_lock = threading.Lock()
_queue = queue.Queue()
_worker = None
_loaded = False


class StudioError(Exception):
    pass


def _guard(request: Request):
    if os.environ.get("BILLING_ENABLED", "").lower() in ("1", "true", "yes"):
        raise HTTPException(status_code=404, detail="Not found")
    origin = request.headers.get("origin")
    if origin and (urlparse(origin).hostname or "") not in LOCAL_HOSTS:
        raise HTTPException(status_code=403, detail="Only the local dashboard can use this")


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _job_dir(job_id):
    if not isinstance(job_id, str) or not _ID.match(job_id):
        raise HTTPException(status_code=404, detail="Not found")
    return os.path.join(ROOT, job_id)


def clean_name(name):
    base = os.path.basename(str(name or "").replace("\\", "/"))
    base = " ".join(_BAD_NAME.sub(" ", base).split())
    return base[:120] or "video"


def download_name(job, suffix, ext):
    stem = os.path.splitext(job.get("name") or "video")[0] or "video"
    return f"{stem}_{suffix}{ext}"


def _num(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v == v and v >= 0 else None


def _from_disk(job_id, data):
    ext = data.get("ext")
    if ext not in VIDEO_EXTS:
        return None
    lang = data.get("language")
    job = {
        "id": job_id,
        "name": clean_name(data.get("name")),
        "ext": ext,
        "language": lang if lang in LANGUAGES else "auto",
        "style": cstyle.resolve(data.get("style") if isinstance(data.get("style"), dict) else {}),
        "state": data.get("state") if data.get("state") in ("queued", "running", "done", "error", "cancelled") else "error",
        "stage": str(data.get("stage") or "")[:40],
        "progress": None,
        "error": str(data.get("error") or "")[:400],
        "created": _num(data.get("created")) or 0.0,
        "finished": _num(data.get("finished")),
        "duration": _num(data.get("duration")),
        "detected": str(data.get("detected") or "")[:12],
        "words": int(_num(data.get("words")) or 0),
        "log": [str(x)[:500] for x in (data.get("log") or [])[-LOG_LINES:] if isinstance(x, str)],
    }
    if job["state"] in ACTIVE:
        job["state"] = "error"
        job["error"] = "Stopped by a server restart. Run it again."
    return job


def _ensure_loaded():
    global _loaded
    with _lock:
        if _loaded:
            return
        _loaded = True
        if not os.path.isdir(ROOT):
            return
        for name in os.listdir(ROOT):
            if not _ID.match(name) or name in _jobs:
                continue
            data = _read_json(os.path.join(ROOT, name, "job.json"))
            job = _from_disk(name, data) if data else None
            if job:
                _jobs[name] = job


def _save(job):
    path = os.path.join(ROOT, job["id"])
    if not os.path.isdir(path):
        return
    data = {k: v for k, v in job.items() if k != "progress"}
    data["log"] = job["log"][-LOG_LINES:]
    try:
        _write_json(os.path.join(path, "job.json"), data)
    except OSError:
        pass


def _view(job):
    path = os.path.join(ROOT, job["id"])
    return {
        "id": job["id"],
        "name": job["name"],
        "language": job["language"],
        "state": job["state"],
        "stage": job["stage"],
        "progress": job["progress"],
        "error": job["error"],
        "created": job["created"],
        "finished": job["finished"],
        "duration": job["duration"],
        "detected": job["detected"],
        "words": job["words"],
        "style": job["style"],
        "hasVideo": job["state"] != "running" and os.path.isfile(os.path.join(path, OUTPUT_VIDEO)),
        "hasSrt": os.path.isfile(os.path.join(path, OUTPUT_SRT)),
        "log": job["log"][-30:],
    }


def _get(job_id):
    _ensure_loaded()
    _job_dir(job_id)
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Not found")
    return job


def _log(job, line):
    job["log"].append(line[:500])
    if len(job["log"]) > LOG_LINES * 2:
        del job["log"][:-LOG_LINES]


def handle_line(job, line):
    line = line.rstrip()
    if not line:
        return False
    if line.startswith("STAGE "):
        job["stage"] = line[6:].strip()[:40]
        job["progress"] = None
        return True
    if line.startswith("META "):
        try:
            meta = json.loads(line[5:])
        except ValueError:
            return False
        if isinstance(meta, dict):
            job["detected"] = str(meta.get("detected") or "")[:12]
            job["duration"] = _num(meta.get("duration"))
            job["words"] = int(_num(meta.get("words")) or 0)
        return True
    if line.startswith("ERROR "):
        job["error"] = line[6:].strip()[:400]
        _log(job, line)
        return True
    m = _PROGRESS.search(line)
    if m:
        job["progress"] = min(100, int(m.group(1)))
    _log(job, line)
    return bool(m)


def _child_env(language):
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["WHISPER_MODEL"] = STUDIO_MODEL
    if language in subtitles.SOURCE_LANGUAGES:
        env["SOURCE_LANGUAGE"] = language
    else:
        env.pop("SOURCE_LANGUAGE", None)
    return env


def _kill(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, 9)
        except OSError:
            proc.kill()


def _run(job_id):
    with _lock:
        job = _jobs.get(job_id)
        if not job or job["state"] != "queued":
            return
        job.update(state="running", stage="starting", progress=None, error="", finished=None)
    _save(job)
    here = os.path.dirname(os.path.abspath(__file__))
    cmd = [sys.executable, os.path.join(here, "subtitle_studio.py"), os.path.abspath(os.path.join(ROOT, job_id))]
    extra = {"creationflags": NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    try:
        proc = subprocess.Popen(cmd, cwd=here, env=_child_env(job["language"]), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", **extra)
    except OSError as e:
        job.update(state="error", error=f"Could not start: {e}", finished=time.time())
        _save(job)
        return
    _procs[job_id] = proc
    if job["state"] == "cancelled":
        _kill(proc)
    try:
        for line in proc.stdout:
            if handle_line(job, line):
                _save(job)
        proc.wait()
    finally:
        _procs.pop(job_id, None)
    with _lock:
        if job["state"] == "cancelled":
            pass
        elif proc.returncode == 0 and os.path.isfile(os.path.join(ROOT, job_id, OUTPUT_VIDEO)):
            job.update(state="done", stage="done", progress=None, error="")
        else:
            job.update(state="error", error=job["error"] or "Subtitling failed. See the log.")
        job["finished"] = time.time()
    _save(job)


def _work():
    while True:
        job_id = _queue.get()
        try:
            _run(job_id)
        except Exception as e:
            job = _jobs.get(job_id)
            if job:
                job.update(state="error", error=f"{type(e).__name__}: {e}"[:400], finished=time.time())
                _save(job)
        finally:
            _queue.task_done()


def _enqueue(job):
    global _worker
    with _lock:
        job.update(state="queued", stage="waiting", progress=None, error="", finished=None)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_work, name="subtitle-studio", daemon=True)
            _worker.start()
    _save(job)
    _queue.put(job["id"])


def _parse_style(raw):
    if raw in (None, ""):
        return cstyle.resolve({})
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        raise HTTPException(status_code=400, detail="caption_style must be JSON")
    return cstyle.resolve(value if isinstance(value, dict) else {})


@router.get("/api/subtitle-studio")
async def studio_list(request: Request):
    _guard(request)
    await asyncio.to_thread(_ensure_loaded)
    jobs = sorted(_jobs.values(), key=lambda j: j["created"], reverse=True)
    return {"jobs": [_view(j) for j in jobs], "model": STUDIO_MODEL, "languages": list(LANGUAGES)}


@router.post("/api/subtitle-studio")
async def studio_create(request: Request, file: UploadFile = File(...), language: str = Form("gu"),
                        caption_style: Optional[str] = Form(None)):
    _guard(request)
    _ensure_loaded()
    language = str(language or "auto").strip().lower()
    if language not in LANGUAGES:
        raise HTTPException(status_code=400, detail=f"language must be one of {', '.join(LANGUAGES)}")
    ext = os.path.splitext(str(file.filename or ""))[1].lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(status_code=400, detail=f"Upload a video ({', '.join(VIDEO_EXTS)})")
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="That video is too large")
    style = _parse_style(caption_style)
    job_id = uuid.uuid4().hex
    path = os.path.join(ROOT, job_id)
    os.makedirs(path, exist_ok=True)

    def copy():
        with open(os.path.join(path, "source" + ext), "wb") as out:
            shutil.copyfileobj(file.file, out, 1024 * 1024)
    try:
        await asyncio.to_thread(copy)
    except OSError as e:
        shutil.rmtree(path, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Could not save the upload: {e}")
    job = {"id": job_id, "name": clean_name(file.filename), "ext": ext, "language": language, "style": style,
           "state": "queued", "stage": "waiting", "progress": None, "error": "", "created": time.time(),
           "finished": None, "duration": None, "detected": "", "words": 0, "log": []}
    with _lock:
        _jobs[job_id] = job
    _enqueue(job)
    return _view(job)


@router.get("/api/subtitle-studio/{job_id}")
async def studio_get(request: Request, job_id: str):
    _guard(request)
    return _view(_get(job_id))


@router.post("/api/subtitle-studio/{job_id}/run")
async def studio_rerun(request: Request, job_id: str):
    _guard(request)
    job = _get(job_id)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if job["state"] in ACTIVE:
        raise HTTPException(status_code=409, detail="This video is already being subtitled")
    if isinstance(body, dict) and body.get("caption_style") is not None:
        job["style"] = _parse_style(body.get("caption_style"))
    _enqueue(job)
    return _view(job)


@router.post("/api/subtitle-studio/{job_id}/cancel")
async def studio_cancel(request: Request, job_id: str):
    _guard(request)
    job = _get(job_id)
    with _lock:
        if job["state"] not in ACTIVE:
            return _view(job)
        job.update(state="cancelled", stage="", progress=None, error="Cancelled.", finished=time.time())
        proc = _procs.get(job_id)
    if proc is not None:
        await asyncio.to_thread(_kill, proc)
    _save(job)
    return _view(job)


@router.delete("/api/subtitle-studio/{job_id}")
async def studio_delete(request: Request, job_id: str):
    _guard(request)
    job = _get(job_id)
    with _lock:
        job["state"] = "cancelled"
        proc = _procs.get(job_id)
        _jobs.pop(job_id, None)
    if proc is not None:
        await asyncio.to_thread(_kill, proc)
        await asyncio.to_thread(proc.wait, 30)
    await asyncio.to_thread(shutil.rmtree, os.path.join(ROOT, job_id), True)
    return {"ok": True}


@router.get("/api/subtitle-studio/{job_id}/file/{kind}")
async def studio_file(request: Request, job_id: str, kind: str, download: int = 0):
    _guard(request)
    job = _get(job_id)
    if kind == "video":
        if job["state"] == "running":
            raise HTTPException(status_code=409, detail="Still working on it")
        path, media, name = OUTPUT_VIDEO, "video/mp4", download_name(job, "subtitled", ".mp4")
    elif kind == "srt":
        path, media, name = OUTPUT_SRT, "application/x-subrip", download_name(job, "subtitles", ".srt")
    else:
        raise HTTPException(status_code=404, detail="Not found")
    full = os.path.join(ROOT, job_id, path)
    if not os.path.isfile(full):
        raise HTTPException(status_code=404, detail="Not ready")
    return FileResponse(full, media_type=media, filename=name,
                        content_disposition_type="attachment" if download else "inline")


def _say(kind, text=""):
    print(f"{kind} {text}".rstrip(), flush=True)


def _preload_cuda_libs():
    if os.name != "nt":
        return
    import ctypes
    import importlib.util
    spec = importlib.util.find_spec("torch")
    if not spec or not spec.origin:
        return
    lib = os.path.join(os.path.dirname(spec.origin), "lib")
    if not os.path.isdir(lib):
        return
    try:
        os.add_dll_directory(lib)
    except OSError:
        pass
    for name in ("cublasLt64_12.dll", "cublas64_12.dll"):
        path = os.path.join(lib, name)
        if os.path.isfile(path):
            try:
                ctypes.WinDLL(path)
            except OSError:
                pass


def pick_device():
    want = os.environ.get("SUBTITLE_STUDIO_DEVICE", "auto").strip().lower()
    if want in ("cpu", "cuda"):
        device = want
    else:
        try:
            import ctranslate2
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            device = "cpu"
    os.environ["WHISPER_DEVICE"] = device
    os.environ["WHISPER_COMPUTE"] = "float16" if device == "cuda" else "int8"
    if device == "cuda":
        _preload_cuda_libs()
    return device


def transcribe(source):
    import transcribe_backends as tb
    device = pick_device()
    cfg = subtitles.get_whisper_config()
    print(f"🎙️ Model {cfg['model_size']} on {device} ({cfg['compute_type']})", flush=True)
    with tb.host_asr_slot():
        try:
            try:
                return subtitles.transcribe_audio(source)
            except tb.NoAudioError:
                raise
            except Exception as e:
                if device == "cpu":
                    raise
                print(f"⚠️ GPU transcription failed ({type(e).__name__}: {str(e)[:200]}), retrying on CPU",
                      flush=True)
                tb.release_models()
                os.environ["WHISPER_DEVICE"] = "cpu"
                os.environ["WHISPER_COMPUTE"] = "int8"
                return subtitles.transcribe_audio(source)
        finally:
            try:
                tb.release_models()
            except Exception as e:
                print(f"⚠️ could not release models ({type(e).__name__}: {e})", flush=True)


def usable_transcript(data):
    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        return False
    for seg in data["segments"]:
        if not isinstance(seg, dict) or not isinstance(seg.get("words", []), list):
            return False
        for w in seg.get("words", []):
            if not isinstance(w, dict) or not isinstance(w.get("word"), str):
                return False
            if _num(w.get("start")) is None or _num(w.get("end")) is None:
                return False
    return True


def _replace(src, dst, tries=20):
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.5)


def _media_duration(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                             capture_output=True, text=True, timeout=60)
        return float(out.stdout.strip().splitlines()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0.0


def run(job_dir):
    job_dir = os.path.abspath(job_dir)
    meta = _read_json(os.path.join(job_dir, "job.json")) or {}
    ext = meta.get("ext")
    if ext not in VIDEO_EXTS:
        raise StudioError("This job has no source video")
    source = os.path.join(job_dir, "source" + ext)
    if not os.path.isfile(source):
        raise StudioError("The source video is missing")
    raw_style = meta.get("style") if isinstance(meta.get("style"), dict) else {}
    style = cstyle.job_style({"CAPTION_STYLE_JSON": json.dumps(cstyle.resolve(raw_style))})
    duration = _media_duration(source)

    transcript_path = os.path.join(job_dir, TRANSCRIPT)
    transcript = _read_json(transcript_path)
    if usable_transcript(transcript):
        print("🎙️ Reusing the saved transcript", flush=True)
    else:
        _say("STAGE", "transcribing")
        transcript = transcribe(source)
        _write_json(transcript_path, transcript)

    words = [w for s in transcript["segments"] for w in (s.get("words") or [])]
    _say("META", json.dumps({"detected": transcript.get("language") or "", "duration": duration,
                             "words": len(words)}))
    if not words:
        raise StudioError("No speech was found in this video")
    end = max([duration] + [float(w["end"]) for w in words]) + 1.0

    _say("STAGE", "writing")
    srt_tmp = os.path.join(job_dir, "subtitles.part.srt")
    if subtitles.generate_srt(transcript, 0.0, end, srt_tmp, SRT_MAX_CHARS, SRT_MAX_SECONDS):
        _replace(srt_tmp, os.path.join(job_dir, OUTPUT_SRT))
    ass = os.path.join(job_dir, "captions.ass")
    if not subtitles.generate_ass(transcript, 0.0, end, ass, **cstyle.ass_options(style)):
        raise StudioError("No captions could be written for this video")

    _say("STAGE", "burning")
    out_tmp = os.path.join(job_dir, "subtitled.part.mp4")
    subtitles.burn_subtitles(source, ass, out_tmp)
    _replace(out_tmp, os.path.join(job_dir, OUTPUT_VIDEO))
    _say("STAGE", "done")


def main(argv):
    if len(argv) != 2:
        print("usage: subtitle_studio.py <job_dir>", flush=True)
        return 2
    try:
        run(argv[1])
    except Exception as e:
        text = " ".join(str(e).split())
        _say("ERROR", (text[-300:] if len(text) > 300 else text) or type(e).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
