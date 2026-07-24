import sys
import cv2
import time
import threading
import queue
import numpy as np
from pipeline.detector import Detector
from analytics.global_engine import GlobalAnalyticsEngine, PersonState
from utils.streamer import Streamer
from config import (QUEUES, CAMERA_VIEW_MODE, MODEL_PATH, DETECTION_CONF,
                    INFERENCE_IMGSZ, DISPLAY_WIDTH, WAIT_TIME_SLA_SEC, SERVICE_RADIUS)

# ─────────────────────────────────────────────────────────────────────────────
# Commercial Overlay Palette  (BGR format for OpenCV)
# ─────────────────────────────────────────────────────────────────────────────

QUEUE_COLORS = {
    "Counter 1": (220, 130, 30),
    "Counter 2": (50,  180,  60),
    # Legacy fallback names
    "Queue 1":   (220, 130, 30),
    "Queue 2":   (50,  180,  60),
}
UNASSIGNED_COLOR = (140, 140, 140)
ABANDONED_COLOR  = (50,   50, 210)
SERVING_COLOR    = (200,  60, 180)

_STATE_BADGE = {
    PersonState.WAITING:         ("WAIT", (0,   200, 220)),
    PersonState.ADVANCING:       ("MOVE", (220, 200,   0)),
    PersonState.AT_HEAD:         ("HEAD", (255, 180,   0)),
    PersonState.SERVING:         ("SERV", (200,  60, 180)),
    PersonState.QUEUE_ASSIGNED:  ("JOIN", (180, 180, 180)),
    PersonState.ABANDONED:       ("ABND", (50,   50, 210)),
    PersonState.SERVED:          ("DONE", (100, 200, 100)),
    PersonState.LOST_GRACE:      ("----", (100, 100, 100)),
}

FONT           = cv2.FONT_HERSHEY_SIMPLEX
FONT_SCALE_SM  = 0.38
FONT_SCALE_HUD = 0.42
FONT_THICK     = 1

_Q_LABEL = {}

VELOCITY_DRAW_THRESHOLD = 30.0


# ─────────────────────────────────────────────────────────────────────────────
# Helper drawing functions — all defensive against empty/None inputs
# ─────────────────────────────────────────────────────────────────────────────

def _text_size(text, scale=FONT_SCALE_SM, thick=FONT_THICK):
    if not text:
        return 0, 0
    (w, h), bl = cv2.getTextSize(text, FONT, scale, thick)
    return w, h + bl


def _draw_pill(frame, x, y, lines, bg_color, text_color=(255, 255, 255),
               padding=3, scale=FONT_SCALE_SM):
    """Draw a minimal label pill. Returns silently if lines is empty."""
    if not lines:
        return

    widths  = [_text_size(l, scale)[0] for l in lines]
    heights = [_text_size(l, scale)[1] for l in lines]

    if not widths or max(widths) == 0:
        return

    box_w = max(widths)  + padding * 2
    box_h = sum(heights) + padding * (len(lines) + 1)

    cv2.rectangle(frame, (x, y), (x + box_w, y + box_h), bg_color, -1)
    cv2.rectangle(frame, (x, y), (x + box_w, y + box_h), (0, 0, 0), 1)

    ty = y + padding + heights[0]
    for i, line in enumerate(lines):
        cv2.putText(frame, line, (x + padding, ty),
                    FONT, scale, text_color, FONT_THICK, cv2.LINE_AA)
        if i + 1 < len(lines):
            ty += heights[i + 1] + padding


def _pill_height(lines, scale=FONT_SCALE_SM, padding=3):
    if not lines:
        return 0
    heights = [_text_size(l, scale)[1] for l in lines]
    return sum(heights) + padding * (len(lines) + 1)


def _draw_hud_panel(frame, x, y, lines, alpha=0.55):
    """Semi-transparent HUD block. Safe against empty lines."""
    if not lines:
        return
    lh  = 18
    pad = 8
    widths = [_text_size(l, FONT_SCALE_HUD)[0] for l in lines]
    if not widths:
        return
    box_w = max(widths) + pad * 2
    box_h = len(lines) * lh + pad * 2

    overlay = frame.copy()
    cv2.rectangle(overlay, (x, y), (x + box_w, y + box_h), (15, 15, 15), -1)
    cv2.addWeighted(overlay, alpha, frame, 1 - alpha, 0, frame)
    cv2.rectangle(frame, (x, y), (x + box_w, y + box_h), (60, 60, 60), 1)

    ty = y + pad + lh - 4
    for line in lines:
        col = (160, 160, 160) if line.startswith("─") or line.endswith("─") else (220, 220, 220)
        if line.startswith("  "):
            col = (200, 200, 200)
        cv2.putText(frame, line, (x + pad, ty),
                    FONT, FONT_SCALE_HUD, col, FONT_THICK, cv2.LINE_AA)
        ty += lh


def _draw_bottom_bar(frame, fps, n_tracked, location, video_ts):
    """Minimal status bar at bottom of frame."""
    h, w = frame.shape[:2]
    bar_h = 24
    overlay = frame.copy()
    cv2.rectangle(overlay, (0, h - bar_h), (w, h), (10, 10, 10), -1)
    cv2.addWeighted(overlay, 0.7, frame, 0.3, 0, frame)

    ts_str = time.strftime("%H:%M:%S")
    vt_str = f"{int(video_ts // 60):02d}:{int(video_ts % 60):02d}"
    parts  = [
        f"FPS {fps:.0f}",
        f"Tracked {n_tracked}",
        f"Cam {location}",
        f"Video {vt_str}",
        ts_str,
    ]
    text = "   |   ".join(parts)
    cv2.putText(frame, text, (8, h - 7),
                FONT, 0.36, (180, 180, 180), 1, cv2.LINE_AA)


def _person_box_color(p):
    if p.state == PersonState.ABANDONED:
        return ABANDONED_COLOR
    if p.state == PersonState.SERVING:
        return SERVING_COLOR
    if p.assigned_queue_id and p.assigned_queue_id in QUEUE_COLORS:
        return QUEUE_COLORS[p.assigned_queue_id]
    return UNASSIGNED_COLOR


def _queue_label(q_id):
    if q_id not in _Q_LABEL:
        keys = list(QUEUES.keys())
        idx  = keys.index(q_id) + 1 if q_id in keys else 0
        _Q_LABEL[q_id] = f"Q{idx}"
    return _Q_LABEL[q_id]


# ─────────────────────────────────────────────────────────────────────────────
# Overlay — single entry point
# ─────────────────────────────────────────────────────────────────────────────

def draw_overlay(frame, all_metrics, persons_dict, results,
                 location_name, video_ts, fps_val, mode="operator"):
    """
    Draws the complete overlay onto `frame` in-place.
    Defensive: any missing/None value is gracefully skipped.
    """
    if frame is None or all_metrics is None:
        return

    # 1. ROI outlines
    for q_id, q_data in QUEUES.items():
        roi_col = QUEUE_COLORS.get(q_id, UNASSIGNED_COLOR)
        dim_col = tuple(int(c * 0.35) for c in roi_col)
        try:
            cv2.polylines(frame, [q_data["roi"]], isClosed=True,
                          color=dim_col, thickness=1, lineType=cv2.LINE_AA)
        except Exception:
            pass

    # 2. Service counter icons
    for q_idx, (q_id, q_data) in enumerate(QUEUES.items()):
        svc_pt  = q_data.get("service_point")
        if svc_pt is None:
            continue
        roi_col = QUEUE_COLORS.get(q_id, UNASSIGNED_COLOR)
        small_r = max(12, SERVICE_RADIUS // 4)
        cv2.circle(frame, svc_pt, small_r, roi_col, 1, cv2.LINE_AA)

        ctr_lbl = f"Ctr {q_idx + 1}"
        tw, th  = _text_size(ctr_lbl, 0.35)
        lx = svc_pt[0] - tw // 2
        ly = svc_pt[1] + small_r + 3
        cv2.rectangle(frame, (lx - 2, ly - th - 1), (lx + tw + 2, ly + 2),
                      (20, 20, 20), -1)
        cv2.putText(frame, ctr_lbl, (lx, ly),
                    FONT, 0.35, roi_col, 1, cv2.LINE_AA)

    # 3. Queue direction arrows
    for q_id, q_data in QUEUES.items():
        metrics = all_metrics.get(q_id, {}) or {}
        spl     = metrics.get("spline_points", []) or []
        roi_col = QUEUE_COLORS.get(q_id, UNASSIGNED_COLOR)
        dim_col = tuple(int(c * 0.6) for c in roi_col)
        if len(spl) >= 2:
            try:
                cv2.arrowedLine(frame, tuple(spl[-1]), tuple(spl[0]),
                                dim_col, 1, tipLength=0.25,
                                line_type=cv2.LINE_AA)
            except Exception:
                pass

    # 4. Person bounding boxes + labels
    pos_map: dict = {}
    for q_id, metrics in all_metrics.items():
        for entry in (metrics or {}).get("queue_table", []):
            try:
                pos_map[entry["id"]] = entry["position"]
            except (KeyError, TypeError):
                pass

    for r in (results or []):
        if r.boxes is None or r.boxes.id is None:
            continue
        try:
            boxes     = r.boxes.xyxy.int().cpu().tolist()
            track_ids = r.boxes.id.int().cpu().tolist()
        except Exception:
            continue

        for box, track_id in zip(boxes, track_ids):
            try:
                x1, y1, x2, y2 = box
            except (ValueError, TypeError):
                continue

            if track_id not in (persons_dict or {}):
                cv2.rectangle(frame, (x1, y1), (x2, y2), (100, 100, 100), 1)
                continue

            p      = persons_dict[track_id]
            state  = p.state
            color  = _person_box_color(p)
            box_th = 1 if state == PersonState.ABANDONED else 2
            cv2.rectangle(frame, (x1, y1), (x2, y2), color, box_th)

            lines = []

            if mode == "debug":
                lines.append(f"ID{track_id}")

            if getattr(p, "assigned_queue_id", None):
                ql  = _queue_label(p.assigned_queue_id)
                pos = pos_map.get(track_id)
                lines.append(f"{ql} #{pos}" if pos else ql)

            badge_text, _ = _STATE_BADGE.get(state, ("", None))
            if badge_text:
                show_wait = state in (PersonState.AT_HEAD, PersonState.SERVING)
                wait_acc  = getattr(p, "wait_accumulated", 0) or 0
                if show_wait and wait_acc >= 1.0:
                    lines.append(f"{badge_text} {int(wait_acc)}s")
                else:
                    lines.append(badge_text)

            if mode == "debug":
                vel = getattr(p, "velocity", 0) or 0
                if vel > VELOCITY_DRAW_THRESHOLD and state not in (PersonState.SERVING, PersonState.ABANDONED):
                    cx = (x1 + x2) // 2
                    cy = (y1 + y2) // 2
                    tip_len = min(10, int(vel * 1.5))
                    cv2.line(frame, (cx, cy), (cx, cy - tip_len), color, 1, cv2.LINE_AA)
                    cv2.circle(frame, (cx, cy - tip_len), 2, color, -1)

            pill_y = max(0, y1 - _pill_height(lines) - 2)
            _draw_pill(frame, x1, pill_y, lines, bg_color=(20, 20, 20))

    # 5. HUD panel (debug only)
    if mode == "debug":
        hud_lines = ["QueueVision AI [DEBUG]"]
        for q_id, metrics in all_metrics.items():
            ql_len  = (metrics or {}).get("queue_length", 0)
            ql_srv  = (metrics or {}).get("serving_count", 0)
            ql_wait = (metrics or {}).get("avg_wait", 0.0) or 0.0
            hs      = (metrics or {}).get("health_score", {}) or {}
            hcat    = hs.get("category", "?") if isinstance(hs, dict) else "?"
            wait_str = f"{ql_wait:.0f}s" if ql_wait >= 1 else "<1s"
            hud_lines += [
                f"──{q_id}──",
                f"  Wait {ql_len}   Srv {ql_srv}",
                f"  Avg {wait_str}   {hcat}",
            ]
        _draw_hud_panel(frame, 8, 8, hud_lines)

    # 6. Bottom status bar
    n_tracked = sum(
        len((metrics or {}).get("queue_ids", []))
        for metrics in all_metrics.values()
    )
    _draw_bottom_bar(frame, fps_val, n_tracked, location_name, video_ts)


# ─────────────────────────────────────────────────────────────────────────────
# Performance Stats (rolling)
# ─────────────────────────────────────────────────────────────────────────────

class PerfStats:
    """Thread-safe rolling performance counters."""
    def __init__(self):
        self._lock          = threading.Lock()
        self.capture_ms     = 0.0
        self.inference_ms   = 0.0
        self.analytics_ms   = 0.0
        self.overlay_ms     = 0.0
        self.encode_ms      = 0.0
        self.stream_ms      = 0.0
        self.fps_capture    = 0.0
        self.fps_inference  = 0.0
        self.fps_stream     = 0.0
        self.frames_dropped = 0
        self._alpha         = 0.1   # EMA smoothing factor

    def update(self, field, value_ms):
        with self._lock:
            old = getattr(self, field, 0.0)
            setattr(self, field, old * (1 - self._alpha) + value_ms * self._alpha)

    def inc_dropped(self):
        with self._lock:
            self.frames_dropped += 1

    def report(self):
        with self._lock:
            return (
                f"[PERF] Capture {self.capture_ms:.1f}ms | "
                f"Infer {self.inference_ms:.1f}ms | "
                f"Analytics {self.analytics_ms:.1f}ms | "
                f"Overlay {self.overlay_ms:.1f}ms | "
                f"Encode {self.encode_ms:.1f}ms | "
                f"Stream {self.stream_ms:.1f}ms | "
                f"FPS cap={self.fps_capture:.1f} inf={self.fps_inference:.1f} "
                f"str={self.fps_stream:.1f} | "
                f"Dropped={self.frames_dropped}"
            )


def _put_nowait_drop(q: queue.Queue, item):
    """Put item into queue. If full, discard the oldest item and insert the new one."""
    try:
        q.put_nowait(item)
    except queue.Full:
        try:
            q.get_nowait()   # drop oldest (stale) frame
        except queue.Empty:
            pass
        try:
            q.put_nowait(item)
        except queue.Full:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# Pipeline Threads
# ─────────────────────────────────────────────────────────────────────────────

def capture_thread(cap, frame_q: queue.Queue, stop_evt: threading.Event,
                   stats: PerfStats):
    """
    Thread 1 — Video Capture
    Reads frames synced to original video FPS. Drops stale frames if inference is slow.
    """
    fps_counter = 0
    fps_timer   = time.time()
    start_wall  = time.time()

    while not stop_evt.is_set():
        t0  = time.perf_counter()
        ret, frame = cap.read()
        if not ret:
            stop_evt.set()
            break
        
        video_ts = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0

        # Synchronize frame reading to original video speed
        elapsed_wall = time.time() - start_wall
        if video_ts > elapsed_wall:
            time.sleep(video_ts - elapsed_wall)

        t1 = time.perf_counter()
        stats.update("capture_ms", (t1 - t0) * 1000)

        _put_nowait_drop(frame_q, (frame, video_ts))

        fps_counter += 1
        elapsed = time.time() - fps_timer
        if elapsed >= 1.0:
            with stats._lock:
                stats.fps_capture = fps_counter / elapsed
            fps_counter = 0
            fps_timer   = time.time()


def inference_thread(frame_q: queue.Queue, result_q: queue.Queue,
                     stop_evt: threading.Event, stats: PerfStats,
                     detector: Detector, display_w: int, display_h: int):
    """
    Thread 2 — YOLO Inference + ByteTrack
    Always operates on the newest available frame.
    """
    fps_counter = 0
    fps_timer   = time.time()

    while not stop_evt.is_set():
        try:
            frame, video_ts = frame_q.get(timeout=0.5)
        except queue.Empty:
            continue

        # Resize for display
        frame = cv2.resize(frame, (display_w, display_h))

        t0 = time.perf_counter()
        try:
            results = detector.track(frame)
        except Exception as e:
            print(f"[WARN] Inference error: {e}")
            continue
        t1 = time.perf_counter()
        stats.update("inference_ms", (t1 - t0) * 1000)

        _put_nowait_drop(result_q, (frame, results, video_ts))

        fps_counter += 1
        elapsed = time.time() - fps_timer
        if elapsed >= 1.0:
            with stats._lock:
                stats.fps_inference = fps_counter / elapsed
            fps_counter = 0
            fps_timer   = time.time()


def analytics_thread(result_q: queue.Queue, annotated_q: queue.Queue,
                     stop_evt: threading.Event, stats: PerfStats,
                     engine: GlobalAnalyticsEngine, streamer: Streamer,
                     location_name: str):
    """
    Thread 3 — Analytics Engine + Overlay Rendering
    Combines analytics + overlay into one step so we only copy the frame once.
    Streams analytics at 2 Hz when values change.
    """
    fps_counter    = 0
    fps_timer      = time.time()
    last_sent_ts   = 0.0
    ANALYTICS_INTERVAL = 0.5   # seconds between full analytics POSTs

    # Rolling FPS for the overlay HUD
    overlay_fps = 0.0
    fps_ov_cnt  = 0
    fps_ov_tmr  = time.time()

    while not stop_evt.is_set():
        try:
            frame, results, video_ts = result_q.get(timeout=0.5)
        except queue.Empty:
            continue

        # ── Analytics ──────────────────────────────────────────────────────
        t0 = time.perf_counter()
        try:
            all_metrics, persons_dict = engine.process_frame(
                results, video_time_sec=video_ts)
        except Exception as e:
            print(f"[WARN] Analytics error: {e}")
            continue
        t1 = time.perf_counter()
        stats.update("analytics_ms", (t1 - t0) * 1000)

        # ── Overlay ────────────────────────────────────────────────────────
        annotated = frame.copy()
        t2 = time.perf_counter()
        try:
            draw_overlay(annotated, all_metrics, persons_dict,
                         results, location_name, video_ts,
                         overlay_fps, mode=streamer.mode)
        except Exception as e:
            print(f"[WARN] Overlay error: {e}")
        t3 = time.perf_counter()
        stats.update("overlay_ms", (t3 - t2) * 1000)

        # Overlay FPS counter
        fps_ov_cnt += 1
        elapsed_ov = time.time() - fps_ov_tmr
        if elapsed_ov >= 1.0:
            overlay_fps = fps_ov_cnt / elapsed_ov
            fps_ov_cnt  = 0
            fps_ov_tmr  = time.time()

        # ── Push annotated frame downstream ────────────────────────────────
        _put_nowait_drop(annotated_q, (annotated, all_metrics, video_ts))

        # ── Analytics streaming throttle — 2 Hz ────────────────────────────
        now = time.time()
        if now - last_sent_ts >= ANALYTICS_INTERVAL:
            last_sent_ts = now
            for q_id, metrics in all_metrics.items():
                try:
                    streamer.send_data(
                        location=f"{location_name} - {q_id}",
                        data_payload=metrics,
                        frame_normal=None   # video frame sent separately
                    )
                except Exception as e:
                    print(f"[WARN] Analytics send error: {e}")


def stream_thread(annotated_q: queue.Queue, stop_evt: threading.Event,
                  stats: PerfStats, streamer: Streamer,
                  location_name: str, target_fps: float = 12.0):
    """
    Thread 4 — Video Streaming
    Encodes and streams annotated frames at target_fps.
    Analytics payload NOT included — only the video frame.
    """
    frame_interval = 1.0 / target_fps
    last_stream_ts = 0.0
    fps_counter    = 0
    fps_timer      = time.time()

    while not stop_evt.is_set():
        try:
            annotated, all_metrics, video_ts = annotated_q.get(timeout=0.5)
        except queue.Empty:
            continue

        # Rate-limit to target FPS
        now = time.time()
        if now - last_stream_ts < frame_interval:
            continue
        last_stream_ts = now

        # ── Encode ──────────────────────────────────────────────────────────
        t0 = time.perf_counter()
        try:
            encoded = streamer.encode_frame(annotated)
        except Exception as e:
            print(f"[WARN] Encode error: {e}")
            continue
        t1 = time.perf_counter()
        stats.update("encode_ms", (t1 - t0) * 1000)

        # ── Stream frame to ALL counters in this location ───────────────────
        t2 = time.perf_counter()
        for q_id in all_metrics:
            try:
                streamer.send_frame_only(
                    location=f"{location_name} - {q_id}",
                    encoded_frame=encoded
                )
            except Exception as e:
                print(f"[WARN] Stream error: {e}")
        t3 = time.perf_counter()
        stats.update("stream_ms", (t3 - t2) * 1000)

        fps_counter += 1
        elapsed = time.time() - fps_timer
        if elapsed >= 1.0:
            with stats._lock:
                stats.fps_stream = fps_counter / elapsed
            fps_counter = 0
            fps_timer   = time.time()


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

def main():
    if len(sys.argv) < 3:
        print("Usage: python main.py <LocationName> <VideoFile>")
        sys.exit()

    location_name = sys.argv[1]
    video_file    = sys.argv[2]
    if video_file.isdigit():
        video_file = int(video_file)

    # Infer best imgsz from config; cap at 960 for throughput
    infer_imgsz = min(INFERENCE_IMGSZ, 960)

    print(f"Starting QueueVision AI for {location_name}")
    print(f"  Camera mode  : {CAMERA_VIEW_MODE}")
    print(f"  Model        : {MODEL_PATH}")
    print(f"  Inference    : imgsz={infer_imgsz}, conf={DETECTION_CONF}")
    print(f"  Pipeline     : threaded producer-consumer (4 threads)")

    detector = Detector(model_path=MODEL_PATH, conf=DETECTION_CONF,
                        imgsz=infer_imgsz)
    engine   = GlobalAnalyticsEngine(QUEUES, CAMERA_VIEW_MODE)
    streamer = Streamer(backend_url="http://localhost:5000/api/ai/crowd-data")

    cap = cv2.VideoCapture(video_file)
    ret, first_frame = cap.read()
    if not ret:
        print("[ERROR] Could not read video source.")
        sys.exit(1)

    h_orig, w_orig = first_frame.shape[:2]
    display_w      = DISPLAY_WIDTH
    display_h      = int(h_orig * (display_w / w_orig))
    print(f"  Native       : {w_orig}x{h_orig}")
    print(f"  Display      : {display_w}x{display_h}")
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

    # ── Bounded inter-thread queues ─────────────────────────────────────────
    frame_q     = queue.Queue(maxsize=2)   # raw frames
    result_q    = queue.Queue(maxsize=2)   # inference results
    annotated_q = queue.Queue(maxsize=3)   # rendered frames + metrics

    stop_evt = threading.Event()
    stats    = PerfStats()

    # ── Launch threads ───────────────────────────────────────────────────────
    threads = [
        threading.Thread(
            target=capture_thread,
            args=(cap, frame_q, stop_evt, stats),
            name="Capture", daemon=True),
        threading.Thread(
            target=inference_thread,
            args=(frame_q, result_q, stop_evt, stats, detector,
                  display_w, display_h),
            name="Inference", daemon=True),
        threading.Thread(
            target=analytics_thread,
            args=(result_q, annotated_q, stop_evt, stats, engine,
                  streamer, location_name),
            name="Analytics", daemon=True),
        threading.Thread(
            target=stream_thread,
            args=(annotated_q, stop_evt, stats, streamer,
                  location_name, 12.0),
            name="Streamer", daemon=True),
    ]

    for t in threads:
        t.start()
    print("  All pipeline threads started. Press Ctrl+C to stop.\n")

    # ── Main thread: performance reporter + graceful shutdown ────────────────
    perf_interval  = 5.0   # seconds between perf reports
    last_report_ts = time.time()

    try:
        while not stop_evt.is_set():
            time.sleep(0.1)
            now = time.time()
            if now - last_report_ts >= perf_interval:
                print(stats.report())
                last_report_ts = now
    except KeyboardInterrupt:
        print("\n[INFO] Shutting down...")

    stop_evt.set()
    for t in threads:
        t.join(timeout=3.0)

    cap.release()
    cv2.destroyAllWindows()
    print("[INFO] Pipeline stopped.")
    print(stats.report())


if __name__ == "__main__":
    main()
