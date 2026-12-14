import os
import shutil
import struct
import subprocess

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import capture
import db

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no ffmpeg")


def boxes(data):
    out, i = [], 0
    while i + 8 <= len(data):
        size = struct.unpack(">I", data[i:i + 4])[0]
        out.append((data[i + 4:i + 8].decode("latin1"), data[i:i + size]))
        i += size
    return out


def fragmented(tmp_path, name, args):
    path = tmp_path / name
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args,
                    "-movflags", "frag_keyframe+empty_moov+default_base_moof", str(path)], check=True)
    parts = boxes(path.read_bytes())
    init = b"".join(b for t, b in parts if t in ("ftyp", "moov"))
    media, pending = [], b""
    for t, b in parts:
        if t in ("moof", "mdat", "styp", "sidx"):
            pending += b
            if t == "mdat":
                media.append(pending)
                pending = b""
    return init, media


@pytest.fixture(scope="module")
def streams(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("frag")
    video = fragmented(tmp, "v.mp4", ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=12",
                                      "-c:v", "libx264", "-g", "20", "-keyint_min", "20", "-sc_threshold", "0"])
    audio = fragmented(tmp, "a.mp4", ["-f", "lavfi", "-i", "sine=frequency=440:duration=12",
                                      "-c:a", "aac", "-frag_duration", "2000000"])
    assert len(video[1]) >= 5 and len(audio[1]) >= 5
    return video, audio


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_stream_is_cut_into_parts_and_muxed(tmp_path, streams):
    (vinit, vmedia), (ainit, amedia) = streams
    clock = Clock()
    cap = capture.Capture("u", "t", str(tmp_path), 6, clock=clock)
    cap.append("video", 'video/mp4; codecs="avc1.64001e"', "init", vinit)
    cap.append("audio", 'audio/mp4; codecs="mp4a.40.2"', "init", ainit)
    for i in range(min(len(vmedia), len(amedia), 6)):
        cap.append("video", "x", "media", vmedia[i])
        cap.append("audio", "x", "media", amedia[i])
        clock.now += 2
    cap.stop()
    done = [p for p in cap.public()["parts"] if p["status"] == "done"]
    assert len(done) >= 2
    for p in done:
        path = os.path.join(cap.dir, p["file"])
        assert p["file"].endswith(".mp4") and p["duration"] > 1
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
                               capture_output=True).stdout.decode()
        assert "video" in probe and "audio" in probe
    assert not any(f.endswith(".mp4") for f in os.listdir(cap.work))


def test_a_new_init_starts_a_new_part(tmp_path, streams):
    (vinit, vmedia), _ = streams
    clock = Clock()
    cap = capture.Capture("u", "t", str(tmp_path), 3600, clock=clock)
    cap.append("video", "video/mp4", "init", vinit)
    cap.append("video", "video/mp4", "media", vmedia[0])
    cap.append("video", "video/mp4", "init", vinit)
    cap.append("video", "video/mp4", "media", vmedia[1])
    assert cap.public()["parts"] == []
    at = vinit.find(b"stsd") + 40
    changed = vinit[:at] + bytes([vinit[at] ^ 1]) + vinit[at + 1:]
    cap.append("video", "video/mp4", "init", changed)
    cap.append("video", "video/mp4", "media", vmedia[2])
    cap.stop()
    assert len(cap.public()["parts"]) == 2


def test_media_before_any_init_is_ignored(tmp_path, streams):
    (vinit, vmedia), _ = streams
    cap = capture.Capture("u", "t", str(tmp_path), 60)
    cap.append("video", "video/mp4", "media", vmedia[0])
    cap.stop()
    assert cap.public()["parts"] == [] and cap.public()["state"] == "stopped"


def make_client():
    app = FastAPI()
    app.include_router(capture.router)
    return TestClient(app)


def test_endpoints_accept_the_extension_and_refuse_other_sites(tmp_path, streams):
    (vinit, vmedia), _ = streams
    db.set_setting("recorder_save_dir", str(tmp_path))
    db.set_setting("recorder_chunk_minutes", 5)
    c = make_client()
    ext = {"Origin": "chrome-extension://abcdef"}
    assert c.get("/api/capture/ping", headers=ext).json() == {"ok": True}
    assert c.get("/api/capture/ping", headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.get("/api/capture/defaults", headers=ext).json() == {"save_dir": str(tmp_path), "chunk_minutes": 5}
    made = c.post("/api/capture/start", json={"url": "https://youtu.be/x", "title": "T"}, headers=ext).json()
    assert made["chunkMinutes"] == 5 and made["dir"].startswith(str(tmp_path))
    url = f"/api/capture/{made['id']}/segment"
    assert c.post(url, params={"track": "video", "kind": "init", "mime": "video/mp4"}, content=vinit, headers=ext).status_code == 200
    assert c.post(url, params={"track": "video", "kind": "media", "mime": "video/mp4"}, content=vmedia[0], headers=ext).status_code == 200
    assert c.post(url, params={"track": "bogus", "kind": "media"}, content=b"x", headers=ext).status_code == 400
    listing = c.get("/api/capture", headers=ext).json()["sessions"][0]
    assert listing["receivedBytes"] > 0 and listing["state"] == "recording"
    stopped = c.post(f"/api/capture/{made['id']}/stop", headers=ext).json()
    assert stopped["state"] == "stopped" and stopped["parts"][0]["status"] == "done"
    assert c.post("/api/capture/nope/stop", headers=ext).status_code == 404


def test_start_needs_a_folder(tmp_path):
    db.set_setting("recorder_save_dir", "")
    c = make_client()
    assert c.post("/api/capture/start", json={"url": "u"}).status_code == 400
    assert c.post("/api/capture/start", json={"save_dir": "relative", "chunk_minutes": 5}).status_code == 400
    assert c.post("/api/capture/start", json={"save_dir": str(tmp_path), "chunk_minutes": 0}).status_code == 400


def ebml(eid, payload, unknown=False):
    size = b"\x01\xff\xff\xff\xff\xff\xff\xff" if unknown else bytes([0x80 | len(payload)])
    return eid + size + payload


def webm_chunk(tracks=b"vp9", cluster=b"data"):
    header = (ebml(b"\x1a\x45\xdf\xa3", b"abc") + ebml(b"\x18\x53\x80\x67", b"", unknown=True)
              + ebml(b"\x15\x49\xa9\x66", b"info") + ebml(b"\x16\x54\xae\x6b", tracks))
    return header, ebml(b"\x1f\x43\xb6\x75", cluster)


def test_webm_chunks_split_at_the_first_cluster():
    header, cluster = webm_chunk()
    got_header, got_media, tracks = capture.webm_split(header + cluster)
    assert got_header == header and got_media == cluster and tracks == b"vp9"
    assert capture.webm_split(cluster) == (b"", cluster, b"")
    assert capture.webm_split(header)[:2] == (header, b"")


def test_every_webm_chunk_carrying_its_own_header_is_kept_as_media(tmp_path):
    cap = capture.Capture("u", "t", str(tmp_path), 3600)
    for i in range(4):
        header, cluster = webm_chunk(cluster=b"cluster%d" % i)
        cap.append("video", 'video/webm; codecs="vp09"', "init", header + cluster)
    assert cap.offset == 0
    cap.tracks["video"].fh.flush()
    body = open(cap.tracks["video"].path, "rb").read()
    assert body.count(b"cluster") == 4 and body.count(b"\x1a\x45\xdf\xa3") == 1
    header, cluster = webm_chunk(tracks=b"av1x")
    cap.append("video", 'video/webm; codecs="vp09"', "init", header + cluster)
    assert cap.offset == 1


def test_an_mp4_init_that_only_differs_in_noise_does_not_start_a_part(tmp_path, streams):
    (vinit, vmedia), _ = streams
    cap = capture.Capture("u", "t", str(tmp_path), 3600)
    cap.append("video", "video/mp4", "init", vinit)
    cap.append("video", "video/mp4", "media", vmedia[0])
    at = vinit.find(b"mvhd") + 20
    noisy = vinit[:at] + bytes([vinit[at] ^ 1]) + vinit[at + 1:]
    cap.append("video", "video/mp4", "init", noisy)
    cap.append("video", "video/mp4", "media", vmedia[1])
    assert cap.offset == 0
