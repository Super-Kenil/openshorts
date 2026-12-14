import facecam


def test_mode_reads_env():
    assert facecam.mode({}) == ""
    assert facecam.mode({"FACECAM_MODE": "Speaking"}) == "speaking"
    assert facecam.mode({"FACECAM_MODE": "off"}) == "off"
    assert facecam.mode({"FACECAM_MODE": "yes"}) == ""


def series(pattern, step=0.2):
    out = []
    for seconds, level in pattern:
        out += [level] * int(round(seconds / step))
    return out


def test_talking_stretch_is_found_with_a_little_lead():
    act = series([(3, 0.3), (4, 6.0), (3, 0.3)])
    runs = facecam.speaking_runs(act)
    assert len(runs) == 1
    start, end = runs[0]
    assert 2.5 <= start <= 3.0 and 6.8 <= end <= 7.2


def test_still_face_is_never_speaking():
    assert facecam.speaking_runs(series([(10, 0.4)])) == []
    assert facecam.speaking_runs([1.0, 2.0]) == []


def test_short_pauses_are_bridged_and_blips_dropped():
    act = series([(2, 0.3), (2, 6.0), (0.4, 0.3), (2, 6.0), (2, 0.3), (0.2, 7.0), (2, 0.3)])
    runs = facecam.speaking_runs(act)
    assert len(runs) == 1 and runs[0][1] - runs[0][0] > 4


def test_scenes_are_cut_where_the_streamer_speaks():
    bounds, plans = facecam.plan_scenes([(0, 300)], [(2.0, 5.0)], 30)
    assert bounds == [(0, 60), (60, 150), (150, 300)]
    assert plans == ["WIDE", "INSET", "WIDE"]


def test_no_speech_keeps_whole_scene_gameplay_only():
    assert facecam.plan_scenes([(0, 300), (300, 600)], [], 30) == ([(0, 300), (300, 600)], ["WIDE", "WIDE"])


def test_speech_across_a_scene_cut_is_split_per_scene():
    bounds, plans = facecam.plan_scenes([(0, 300), (300, 600)], [(8.0, 12.0)], 30)
    assert bounds == [(0, 240), (240, 300), (300, 360), (360, 600)]
    assert plans == ["WIDE", "INSET", "INSET", "WIDE"]


def test_speech_from_the_first_frame_starts_with_the_facecam():
    bounds, plans = facecam.plan_scenes([(0, 90)], [(0.0, 1.0)], 30)
    assert bounds[0] == (0, 30) and plans[0] == "INSET" and plans[-1] == "WIDE"


def test_covered_graph_blurs_the_box_and_keeps_the_game_whole():
    g = facecam.covered_wide_filtergraph(1080, 1920, 608, (1400, 20, 500, 300), lambda w, h, s: "scale=1:1")
    assert "crop=w=500:h=300:x=1400:y=20,gblur" in g and g.endswith("[v]")
