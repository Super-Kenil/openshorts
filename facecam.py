import os

STEP_SECONDS = 0.2
MIN_SPEAK_SECONDS = 0.6
MAX_GAP_SECONDS = 0.8
LEAD_SECONDS = 0.3
MIN_SPREAD = 1.2


def mode(env=None):
    value = str((os.environ if env is None else env).get("FACECAM_MODE", "")).strip().lower()
    return value if value in ("off", "speaking") else ""


def speaking_runs(activity, step=STEP_SECONDS):
    if len(activity) < 4:
        return []
    ordered = sorted(activity)
    lo = ordered[int(len(ordered) * 0.2)]
    hi = ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))]
    if hi - lo < MIN_SPREAD:
        return []
    threshold = max(lo + 0.35 * (hi - lo), MIN_SPREAD)
    flags = [a > threshold for a in activity]
    runs = []
    start = None
    for i, on in enumerate(flags + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            runs.append([start * step, i * step])
            start = None
    merged = []
    for run in runs:
        if merged and run[0] - merged[-1][1] <= MAX_GAP_SECONDS:
            merged[-1][1] = run[1]
        else:
            merged.append(run)
    out = []
    for s, e in merged:
        if e - s >= MIN_SPEAK_SECONDS:
            out.append((max(0.0, s - LEAD_SECONDS), e))
    return out


def mouth_activity(video_path, box, step=STEP_SECONDS):
    import cv2
    import numpy as np

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return []
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    every = max(1, int(round(fps * step)))
    x, y, w, h = box
    series = []
    previous = None
    index = 0
    try:
        while True:
            if index % every:
                if not cap.grab():
                    break
                index += 1
                continue
            ok, frame = cap.read()
            if not ok:
                break
            index += 1
            crop = frame[y:y + h, x + w // 5: x + w - w // 5]
            crop = crop[int(crop.shape[0] * 0.45):]
            if crop.size == 0:
                series.append(0.0)
                continue
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            gray = cv2.resize(gray, (48, 32)).astype(np.float32)
            series.append(0.0 if previous is None else float(np.abs(gray - previous).mean()))
            previous = gray
    finally:
        cap.release()
    return series


def speaking_intervals(video_path, box, step=STEP_SECONDS):
    return speaking_runs(mouth_activity(video_path, box, step), step)


def plan_scenes(scene_boundaries, intervals, fps):
    frames = [(int(round(s * fps)), int(round(e * fps))) for s, e in intervals]
    out_bounds, out_plans = [], []
    for start_f, end_f in scene_boundaries:
        cuts = [(start_f, "WIDE")]
        for a, b in frames:
            a, b = max(a, start_f), min(b, end_f)
            if b <= a:
                continue
            if cuts[-1][0] == a and cuts[-1][1] == "WIDE":
                cuts[-1] = (a, "INSET")
            else:
                cuts.append((a, "INSET"))
            if b < end_f:
                cuts.append((b, "WIDE"))
        for i, (begin, plan) in enumerate(cuts):
            finish = cuts[i + 1][0] if i + 1 < len(cuts) else end_f
            if finish > begin:
                out_bounds.append((begin, finish))
                out_plans.append(plan)
    return out_bounds, out_plans


def covered_wide_filtergraph(out_w, out_h, fg_h, box, blurred_backdrop):
    x, y, w, h = box
    return (
        f"[0:v]split=2[bga][fga];"
        f"[bga]{blurred_backdrop(out_w, out_h, 12)}[bg];"
        f"[fga]split=2[m][c];"
        f"[c]crop=w={w}:h={h}:x={x}:y={y},gblur=sigma=40[cb];"
        f"[m][cb]overlay=x={x}:y={y}[clean];"
        f"[clean]scale=-2:{fg_h},crop=w=min(iw\\,{out_w}):h=ih[fg];"
        f"[bg][fg]overlay=x=(W-w)/2:y=(H-h)/2,setsar=1[v]"
    )
