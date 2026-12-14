import os
import sys
import time
import types

import live_clipper


def test_read_segments_parses_completed_parts(tmp_path):
    p = tmp_path / "list_1.csv"
    p.write_text("part_00000.mp4,0.000000,1200.016667\n"
                 "part_00001.mp4,1200.016667,1800.5\n"
                 "garbage\n")
    assert live_clipper.read_segments(str(p)) == [
        ("part_00000.mp4", 0.0, 1200.016667),
        ("part_00001.mp4", 1200.016667, 1800.5),
    ]


def test_read_segments_missing_file_is_empty(tmp_path):
    assert live_clipper.read_segments(str(tmp_path / "nope.csv")) == []


def test_recorder_cmd_writes_fragmented_mp4_chunks(tmp_path):
    formats = [{"url": "https://v.example/v.m3u8", "http_headers": {"User-Agent": "UA"}},
               {"url": "https://v.example/a.m3u8"}]
    cmd = live_clipper.recorder_cmd(formats, "chunks", str(tmp_path), 2, 7, 1200)
    assert cmd[cmd.index("-map") + 1] == "0:v:0"
    assert "1:a:0" in cmd
    assert cmd[cmd.index("-segment_time") + 1] == "1200"
    assert cmd[cmd.index("-segment_start_number") + 1] == "7"
    assert cmd[cmd.index("-segment_format") + 1] == "mp4"
    assert "frag_keyframe" in cmd[cmd.index("-segment_format_options") + 1]
    assert cmd[cmd.index("-segment_list") + 1] == os.path.join(str(tmp_path), "list_2.csv")
    assert cmd[-1] == os.path.join("chunks", "part_%05d.mp4")
    assert cmd[cmd.index("-user_agent") + 1] == "UA"


def test_recorder_cmd_single_muxed_input():
    cmd = live_clipper.recorder_cmd([{"url": "https://v.example/av.m3u8"}], "c", "s", 1, 0, 600)
    assert "0:a:0" in cmd


def test_slug_is_filename_safe():
    assert live_clipper.slug('Why "this" works? / no:way') == "Why-this-works-no-way"
    assert live_clipper.slug("") == "clip"
    assert live_clipper.slug("जब कोई हद पार कर दे! 😂 #shorts") == "shorts"


def test_romanize_keeps_ascii_titles_without_a_model_call():
    assert live_clipper.romanize("Already English") == "Already English"
    assert len(live_clipper.slug("x" * 200)) == 60


def test_upcoming_errors_are_recognised():
    assert live_clipper.is_upcoming_error("This live event will begin in 3 hours.")
    assert live_clipper.is_upcoming_error("Premieres in 10 minutes")
    assert not live_clipper.is_upcoming_error("Video unavailable")


def test_future_start_time_schedules_the_session(tmp_path):
    s = live_clipper.LiveSession("u", str(tmp_path), 20, start_at=time.time() + 600)
    assert s.state == "scheduled"
    assert live_clipper.LiveSession("u", str(tmp_path), 20).state == "waiting"


def _fake_core(monkeypatch, jobs=None, durations=None):
    core = types.SimpleNamespace(
        jobs=jobs or {},
        _media_duration_seconds=lambda p: (durations or {}).get(os.path.basename(p), 0.0))
    monkeypatch.setitem(sys.modules, "app", core)
    return core


def test_collect_numbers_chunks_and_continues_after_restart(tmp_path, monkeypatch):
    _fake_core(monkeypatch)
    s = live_clipper.LiveSession("u", str(tmp_path), 20)
    os.makedirs(s.state_dir)
    s.run = 2
    with open(os.path.join(s.state_dir, "list_1.csv"), "w") as f:
        f.write("part_00000.mp4,0,1200\npart_00001.mp4,1200,1300\n")
    with open(os.path.join(s.state_dir, "list_2.csv"), "w") as f:
        f.write("part_00002.mp4,0,1200\n")
    s.collect()
    s.collect()
    assert [c["index"] for c in s.chunks] == [0, 1, 2]
    assert [c["duration"] for c in s.chunks] == [1200.0, 100.0, 1200.0]
    assert s.next_index == 3
    assert s.public()["chunkCounts"] == {"recorded": 3}


def test_restore_resumes_and_recovers_chunks_left_on_disk(tmp_path, monkeypatch):
    _fake_core(monkeypatch, jobs={"j-alive": {"status": "processing"}},
               durations={"part_00003.mp4": 412.0})
    s = live_clipper.LiveSession("u", str(tmp_path), 20, language="hi")
    os.makedirs(s.chunk_dir)
    for n in range(4):
        open(os.path.join(s.chunk_dir, f"part_{n:05d}.mp4"), "wb").close()
    s.chunks = [
        {"index": 0, "file": os.path.join(s.chunk_dir, "part_00000.mp4"), "duration": 1200,
         "status": "clipping", "jobId": "j-alive", "clips": 0, "error": None, "recordedAt": None},
        {"index": 1, "file": os.path.join(s.chunk_dir, "part_00001.mp4"), "duration": 1200,
         "status": "clipping", "jobId": "j-gone", "clips": 0, "error": None, "recordedAt": None},
        {"index": 2, "file": os.path.join(s.chunk_dir, "part_00002.mp4"), "duration": 1200,
         "status": "submitting", "jobId": None, "clips": 0, "error": None, "recordedAt": None},
    ]
    s.state = "recording"
    s.next_index = 3
    s.save()

    import json
    with open(os.path.join(s.dir, "session.json"), encoding="utf-8") as f:
        r = live_clipper.LiveSession.restore(json.load(f))

    assert r.id == s.id and r.dir == s.dir and r.language == "hi"
    assert r.state == "waiting"
    assert [c["status"] for c in r.chunks] == ["clipping", "recorded", "recorded", "recorded"]
    assert r.chunks[3]["index"] == 3 and r.chunks[3]["duration"] == 412.0
    assert r.next_index == 4


def test_restore_keeps_a_paused_session_paused(tmp_path, monkeypatch):
    _fake_core(monkeypatch)
    s = live_clipper.LiveSession("u", str(tmp_path), 20)
    os.makedirs(s.chunk_dir)
    s.state = "paused"
    s.save()
    import json
    with open(os.path.join(s.dir, "session.json"), encoding="utf-8") as f:
        r = live_clipper.LiveSession.restore(json.load(f))
    assert r.state == "paused" and r.want_recording is False


def test_record_only_session_keeps_parts_in_the_folder_and_never_clips(tmp_path):
    s = live_clipper.LiveSession("u", str(tmp_path), 20, record_only=True)
    assert s.chunk_dir == s.dir and s.public()["recordOnly"] is True
    s._add_chunk(0, os.path.join(s.dir, "part_00000.mp4"), 1200.0, time.time())
    assert s.chunks[0]["status"] == "saved"
    assert s.saved()["recordOnly"] is True
    again = live_clipper.LiveSession.restore(s.saved())
    assert again.record_only and again.chunk_dir == again.dir
    normal = live_clipper.LiveSession("u", str(tmp_path), 20)
    assert normal.chunk_dir.endswith("chunks") and not normal.record_only


def test_settings_changed_mid_session_apply_to_the_next_clip(tmp_path):
    s = live_clipper.LiveSession("u", str(tmp_path), 20, job_options={"auto_hook": "1"})
    s.update_settings({"caption_style": {"preset": "pill", "font_size": 30},
                       "job_options": {"facecam": "0", "auto_hook": None, "bogus": "x", "target_clips": 3}})
    assert s.caption_style["font_size"] == 30 and s.caption_style["effect"] == "highlight"
    assert s.job_options == {"facecam": "0", "target_clips": "3"}
    assert s.public()["jobOptions"]["facecam"] == "0"
    again = live_clipper.LiveSession.restore(s.saved())
    assert again.caption_style["font_size"] == 30 and again.job_options["facecam"] == "0"


PLAYLIST = ("#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXT-X-MEDIA-SEQUENCE:314\n"
            "#EXT-X-PROGRAM-DATE-TIME:2026-11-18T11:20:00.000+00:00\n"
            + "".join(f"#EXTINF:5.0,\nseg{i}.ts\n" for i in range(720)))


def test_playlist_segments_carry_their_wall_clock_start():
    segs = live_clipper.parse_playlist(PLAYLIST)
    assert len(segs) == 720 and segs[1][0] - segs[0][0] == 5.0
    assert live_clipper.parse_playlist("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nx.m3u8\n") is None


def test_a_stream_position_finds_its_segment_and_reports_the_earliest():
    segs = live_clipper.parse_playlist(PLAYLIST)
    first = segs[0][0]
    index, earliest = live_clipper.locate_segment(segs, first + 301)
    assert index == 60 and earliest == first
    index, earliest = live_clipper.locate_segment(segs, first - 60)
    assert index is None and earliest == first


def test_position_formatting_and_start_index_flag():
    assert live_clipper.fmt_position(4455) == "01:14:15"
    cmd = live_clipper.recorder_cmd([{"url": "v"}, {"url": "a"}], "c", "s", 1, 0, 60, [12, 12])
    assert cmd.count("-live_start_index") == 2 and cmd[cmd.index("-live_start_index") + 1] == "12"
    assert "-live_start_index" not in live_clipper.recorder_cmd([{"url": "v"}, {"url": "a"}], "c", "s", 1, 0, 60)


def test_stream_start_prefers_the_actual_start():
    now = time.time()
    assert live_clipper.stream_start({"release_timestamp": now - 100, "timestamp": now - 9999}) == now - 100
    assert live_clipper.stream_start({"timestamp": now - 50}) == now - 50
    assert live_clipper.stream_start({"release_timestamp": now + 500}) is None


def test_quality_selector_caps_at_the_choice_and_defaults_to_highest():
    assert "height<=" not in live_clipper.format_for(None).split("/")[0]
    assert "[height=1080]" in live_clipper.format_for(1080)
    assert "[height=720]" in live_clipper.format_for("720")
    assert live_clipper.format_for("bad") == live_clipper.format_for(0)


def test_only_the_streams_own_hls_qualities_are_listed():
    info = {"formats": [
        {"height": 1080, "fps": 60, "vcodec": "avc1.64", "protocol": "m3u8_native"},
        {"height": 1080, "fps": 30, "vcodec": "avc1.64", "protocol": "m3u8_native"},
        {"height": 720, "fps": 30, "vcodec": "avc1.4d", "protocol": "m3u8_native"},
        {"height": 2160, "fps": 30, "vcodec": "vp09", "protocol": "https"},
        {"height": None, "vcodec": "none", "protocol": "m3u8_native"},
    ]}
    out = live_clipper.list_qualities(info)
    assert [q["height"] for q in out] == [1080, 720]
    assert out[0]["label"] == "1080p60 · avc1" and out[1]["label"] == "720p · avc1"


def test_session_remembers_its_quality(tmp_path):
    s = live_clipper.LiveSession("u", str(tmp_path), 20, quality="720")
    assert s.quality == 720 and s.public()["quality"] == 720
    assert live_clipper.LiveSession.restore(s.saved()).quality == 720
    assert live_clipper.LiveSession("u", str(tmp_path), 20).quality is None


def test_js_runtime_is_picked_from_what_is_installed(monkeypatch):
    monkeypatch.setattr(live_clipper.shutil, "which", lambda n: "/x/bun" if n == "bun" else None)
    assert live_clipper.js_runtimes() == {"bun": {}}
    monkeypatch.setattr(live_clipper.shutil, "which", lambda n: None)
    assert live_clipper.js_runtimes() == {}


def test_cookie_file_is_only_ever_used_for_youtube(tmp_path, monkeypatch):
    jar = tmp_path / "c.txt"
    jar.write_text("# Netscape HTTP Cookie File\n")
    monkeypatch.setenv("LIVE_COOKIES_FILE", str(jar))
    assert live_clipper.cookie_file_for("https://www.youtube.com/live/abc") == str(jar)
    assert live_clipper.cookie_file_for("https://youtu.be/abc") == str(jar)
    assert live_clipper.cookie_file_for("https://www.twitch.tv/abc") is None
    assert live_clipper.cookie_file_for("https://evil-youtube.com.example/abc") is None
    with live_clipper._CookieCopy("https://www.youtube.com/live/abc") as copy:
        assert copy and copy != str(jar) and os.path.isfile(copy)
    assert not os.path.exists(copy)
    monkeypatch.setenv("LIVE_COOKIES_FILE", str(tmp_path / "missing.txt"))
    assert live_clipper.cookie_file_for("https://www.youtube.com/live/abc") is None
