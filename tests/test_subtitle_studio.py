import contextlib
import json
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import subtitle_studio as ss
import subtitles
import transcribe_backends as tb


@pytest.fixture
def studio(tmp_path, monkeypatch):
    root = tmp_path / "studio"
    monkeypatch.setattr(ss, "ROOT", str(root))
    monkeypatch.setattr(ss, "_jobs", {})
    monkeypatch.setattr(ss, "_loaded", False)
    monkeypatch.delenv("BILLING_ENABLED", raising=False)
    queued = []

    def fake_enqueue(job):
        job.update(state="queued", stage="waiting")
        ss._save(job)
        queued.append(job["id"])
    monkeypatch.setattr(ss, "_enqueue", fake_enqueue)
    app = FastAPI()
    app.include_router(ss.router)
    return TestClient(app), root, queued


def _transcript():
    words = [{"word": " આજે", "start": 0.0, "end": 0.4}, {"word": " આપણે", "start": 0.4, "end": 0.9},
             {"word": " વાત", "start": 0.9, "end": 1.3}]
    return {"text": "આજે આપણે વાત", "language": "gu",
            "segments": [{"start": 0.0, "end": 1.3, "text": "આજે આપણે વાત", "words": words}]}


def test_gujarati_uses_turbo_unless_overridden(monkeypatch):
    monkeypatch.setenv("SOURCE_LANGUAGE", "gu")
    monkeypatch.delenv("WHISPER_MODEL_GU", raising=False)
    monkeypatch.setenv("WHISPER_MODEL", "small")
    assert subtitles.get_whisper_config()["model_size"] == "large-v3-turbo"
    monkeypatch.setenv("WHISPER_MODEL_GU", "/models/indicwhisper-gu-ct2")
    assert subtitles.get_whisper_config()["model_size"] == "/models/indicwhisper-gu-ct2"
    monkeypatch.setenv("SOURCE_LANGUAGE", "hi")
    monkeypatch.delenv("WHISPER_MODEL_HI", raising=False)
    assert subtitles.get_whisper_config()["model_size"] == "small"


def test_child_env_sets_language_and_studio_model(monkeypatch):
    monkeypatch.setenv("SOURCE_LANGUAGE", "en")
    env = ss._child_env("gu")
    assert env["SOURCE_LANGUAGE"] == "gu" and env["WHISPER_MODEL"] == ss.STUDIO_MODEL
    assert "SOURCE_LANGUAGE" not in ss._child_env("auto")


def test_handle_line_reads_stage_progress_meta_and_error():
    job = {"stage": "", "progress": None, "log": [], "error": "", "detected": "", "duration": None, "words": 0}
    assert ss.handle_line(job, "STAGE transcribing\n")
    assert job["stage"] == "transcribing"
    assert ss.handle_line(job, "🎙️ Transcribing… 50% (12s)")
    assert job["progress"] == 50
    assert ss.handle_line(job, 'META {"detected": "gu", "duration": 61.5, "words": 120}')
    assert (job["detected"], job["duration"], job["words"]) == ("gu", 61.5, 120)
    assert ss.handle_line(job, "ERROR No speech was found in this video")
    assert job["error"] == "No speech was found in this video"
    assert not ss.handle_line(job, "plain log line")
    assert job["log"][-1] == "plain log line"


def test_names_are_cleaned_for_display_and_download():
    assert ss.clean_name('C:\\x\\my "talk"?.mp4') == "my talk .mp4"
    assert ss.clean_name("") == "video"
    assert ss.download_name({"name": "વાત.mp4"}, "subtitled", ".mp4") == "વાત_subtitled.mp4"


def test_from_disk_rejects_bad_ext_and_marks_interrupted_jobs():
    assert ss._from_disk("a" * 32, {"ext": ".exe"}) is None
    job = ss._from_disk("a" * 32, {"ext": ".mp4", "state": "running", "language": "xx", "name": "v.mp4"})
    assert job["state"] == "error" and "restart" in job["error"]
    assert job["language"] == "auto"


def test_upload_creates_a_queued_job(studio):
    client, root, queued = studio
    r = client.post("/api/subtitle-studio", files={"file": ("talk.mp4", b"fake video", "video/mp4")},
                    data={"language": "gu", "caption_style": json.dumps({"preset": "pill"})})
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["state"] == "queued" and job["language"] == "gu" and job["style"]["preset"] == "pill"
    assert queued == [job["id"]]
    assert (root / job["id"] / "source.mp4").read_bytes() == b"fake video"
    assert json.loads((root / job["id"] / "job.json").read_text(encoding="utf-8"))["ext"] == ".mp4"
    assert [j["id"] for j in client.get("/api/subtitle-studio").json()["jobs"]] == [job["id"]]
    assert client.get(f"/api/subtitle-studio/{job['id']}/file/video").status_code == 404
    assert client.delete(f"/api/subtitle-studio/{job['id']}").status_code == 200
    assert not (root / job["id"]).exists()


def test_upload_refuses_bad_input_and_foreign_origins(studio):
    client, _root, queued = studio
    bad_ext = client.post("/api/subtitle-studio", files={"file": ("x.exe", b"x", "application/octet-stream")})
    assert bad_ext.status_code == 400
    bad_lang = client.post("/api/subtitle-studio", files={"file": ("x.mp4", b"x", "video/mp4")},
                           data={"language": "xx"})
    assert bad_lang.status_code == 400
    foreign = client.get("/api/subtitle-studio", headers={"origin": "https://evil.example"})
    assert foreign.status_code == 403
    assert client.get("/api/subtitle-studio/not-an-id").status_code == 404
    assert queued == []


def test_studio_is_off_in_cloud(studio, monkeypatch):
    client, _root, _queued = studio
    monkeypatch.setenv("BILLING_ENABLED", "true")
    assert client.get("/api/subtitle-studio").status_code == 404


def _job_dir(tmp_path):
    d = tmp_path / "job"
    d.mkdir()
    (d / "source.mp4").write_bytes(b"video")
    (d / "job.json").write_text(json.dumps({"ext": ".mp4", "style": {"preset": "default"}}), encoding="utf-8")
    return d


def test_run_writes_srt_ass_and_video_then_reuses_the_transcript(tmp_path, monkeypatch):
    d = _job_dir(tmp_path)
    calls = {"asr": 0, "burn": []}

    def fake_transcribe(source):
        calls["asr"] += 1
        return _transcript()

    def fake_burn(video, sub, out, **kw):
        calls["burn"].append((video, sub))
        with open(out, "wb") as f:
            f.write(b"burned")
    monkeypatch.setattr(ss, "transcribe", fake_transcribe)
    monkeypatch.setattr(ss, "_media_duration", lambda p: 2.0)
    monkeypatch.setattr(subtitles, "burn_subtitles", fake_burn)

    ss.run(str(d))
    assert calls["asr"] == 1
    assert (d / "subtitled.mp4").read_bytes() == b"burned"
    assert "આજે" in (d / "subtitles.srt").read_text(encoding="utf-8-sig")
    assert "આપણે" in (d / "captions.ass").read_text(encoding="utf-8-sig")
    assert calls["burn"][0] == (str(d / "source.mp4"), str(d / "captions.ass"))

    ss.run(str(d))
    assert calls["asr"] == 1 and len(calls["burn"]) == 2


def test_run_fails_clearly_without_speech(tmp_path, monkeypatch):
    d = _job_dir(tmp_path)
    monkeypatch.setattr(ss, "transcribe", lambda s: {"language": "gu", "segments": []})
    monkeypatch.setattr(ss, "_media_duration", lambda p: 2.0)
    with pytest.raises(ss.StudioError):
        ss.run(str(d))
    assert ss.main(["x", str(d)]) == 1


def test_gpu_failure_retries_on_cpu(monkeypatch):
    attempts = []

    def fake_transcribe_audio(path):
        attempts.append(os.environ.get("WHISPER_DEVICE"))
        if len(attempts) == 1:
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
        return _transcript()

    def fake_pick():
        os.environ["WHISPER_DEVICE"] = "cuda"
        os.environ["WHISPER_COMPUTE"] = "float16"
        return "cuda"
    monkeypatch.setenv("WHISPER_DEVICE", "cpu")
    monkeypatch.setenv("WHISPER_COMPUTE", "int8")
    monkeypatch.setattr(ss, "pick_device", fake_pick)
    monkeypatch.setattr(subtitles, "transcribe_audio", fake_transcribe_audio)
    monkeypatch.setattr(tb, "host_asr_slot", contextlib.nullcontext)
    monkeypatch.setattr(tb, "release_models", lambda: None)
    assert ss.transcribe("x.mp4")["language"] == "gu"
    assert attempts == ["cuda", "cpu"]


def test_usable_transcript_rejects_malformed_data():
    assert ss.usable_transcript(_transcript())
    assert not ss.usable_transcript(None)
    assert not ss.usable_transcript({"segments": [{"words": [{"word": 1, "start": 0, "end": 1}]}]})
    assert not ss.usable_transcript({"segments": [{"words": [{"word": " a", "start": "x", "end": 1}]}]})
