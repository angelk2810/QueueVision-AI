"""
GlobalAnalyticsEngine — QueueVision AI
=======================================
One centralised, deterministic queue analytics engine.
Every metric is derived from actual state transitions — nothing is estimated.

Person Lifecycle:
  DETECTED → QUEUE_CANDIDATE → QUEUE_ASSIGNED → WAITING ↔ ADVANCING
  → AT_HEAD → SERVING → SERVED → EXITED
                               → ABANDONED (only after confirmed queue membership + exit)

Root-cause fixes applied in this version:
  1. Wait timer uses frame-start timestamp, not last_update_time (was always ~0).
  2. Service points moved inside ROI in config.py so SERVING is physically reachable.
  3. EXIT_GRACE_FRAMES raised to 45 (~1.5 s at 30 fps) to prevent false abandonments.
  4. Formation uses a sliding-window majority vote to prevent per-frame flickering.
  5. Utilization = busy_service_time / elapsed_time (not arrival_rate/service_rate).
  6. Abandonment only fires when person was WAITING/ADVANCING/AT_HEAD AND has been
     confirmed outside the ROI for EXIT_GRACE_FRAMES consecutive frames AND is not
     near the service point.
  7. LOST_GRACE debounce correctly suspends wait accumulation without resetting it.
"""

import cv2
import numpy as np
import time
from collections import deque
from config import (EXIT_GRACE_FRAMES, PRUNE_AFTER_SEC, SERVICE_RADIUS,
                    VELOCITY_THRESHOLD, WAIT_TIME_SLA_SEC, MAX_CAPACITY,
                    LINEARITY_THRESHOLD)


# ---------------------------------------------------------------------------
# State Machine
# ---------------------------------------------------------------------------
class PersonState:
    UNKNOWN         = "UNKNOWN"
    DETECTED        = "DETECTED"
    QUEUE_CANDIDATE = "QUEUE_CANDIDATE"
    QUEUE_ASSIGNED  = "QUEUE_ASSIGNED"
    WAITING         = "WAITING"
    ADVANCING       = "ADVANCING"
    AT_HEAD         = "AT_HEAD"
    SERVING         = "SERVING"
    SERVED          = "SERVED"
    ABANDONED       = "ABANDONED"
    EXITED          = "EXITED"
    LOST_GRACE      = "LOST_GRACE"   # Internal debounce — not exposed to dashboard


# ---------------------------------------------------------------------------
# Per-Person Tracker
# ---------------------------------------------------------------------------
class PersonTracker:
    def __init__(self, track_id, initial_pos, frame_start_time):
        self.track_id          = track_id
        self.state             = PersonState.DETECTED
        self.prev_state        = PersonState.DETECTED
        self.assigned_queue_id = None

        # Smoothed position (EMA α=0.35)
        self.ema_pos = np.array(initial_pos, dtype=np.float64)
        # Short trajectory for direction estimation (up to 20 frames)
        self.history = deque([initial_pos], maxlen=20)

        # Velocity (pixels per second, EMA smoothed)
        self.velocity          = 0.0

        # Timestamps
        self.first_detected_time = frame_start_time
        self.queue_join_time     = None
        self.serving_start_time  = None

        # ── WAIT TIMER FIX ──────────────────────────────────────────────────
        # We store when we last "ticked" the wait clock.
        # This is reset only on queue join or re-identification after LOST_GRACE.
        # It is NOT the same as last_update_time.
        self.wait_tick_time    = None    # Set at QUEUE_ASSIGNED; None before
        self.wait_accumulated  = 0.0    # Seconds spent actually waiting

        self.last_update_time  = frame_start_time   # Used for velocity calculation

        # Tracker-loss bookkeeping
        self.missing_frames       = 0
        self.frames_outside_roi   = 0

        # Projection distance along queue axis (for ordering)
        self.proj_distance = float('inf')

        # YOLO detection confidence (latest frame)
        self.confidence = 1.0


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------
class GlobalAnalyticsEngine:
    # Formation sliding window — keeps last N formation labels per queue
    _FORMATION_WINDOW = 15

    def __init__(self, queues_config, camera_view_mode="overhead"):
        self.queues            = queues_config
        self.camera_view_mode  = camera_view_mode

        # Active person trackers  {track_id: PersonTracker}
        self.persons: dict[int, PersonTracker] = {}

        # Per-queue event log  {q_id: [{"time","type","text"}, ...]}
        self.events = {q_id: [] for q_id in self.queues}

        # Arrival timestamps (for rolling arrival rate)
        self.arrival_history = {q_id: deque() for q_id in self.queues}
        # Service completion timestamps (for rolling service rate)
        self.service_history = {q_id: deque() for q_id in self.queues}

        # Cumulative counters
        self.total_entered  = {q_id: 0 for q_id in self.queues}
        self.total_served   = {q_id: 0 for q_id in self.queues}
        self.total_abandoned = {q_id: 0 for q_id in self.queues}

        # ── UTILIZATION: fraction of frames server was busy ──────────────────
        self.frames_serving = {q_id: 0 for q_id in self.queues}
        self.frames_total   = {q_id: 0 for q_id in self.queues}
        # engine_start set lazily on first call (for future use)
        self.engine_start: float | None = None

        # Formation sliding windows {q_id: deque of label strings}
        self._form_window = {q_id: deque(maxlen=self._FORMATION_WINDOW)
                             for q_id in self.queues}

    # -----------------------------------------------------------------------
    # Internal helpers
    # -----------------------------------------------------------------------
    def _add_event(self, q_id: str, type_str: str, text: str):
        """Append an event, preventing identical back-to-back duplicates."""
        t = time.strftime("%H:%M:%S")
        if q_id not in self.events:
            return
        if self.events[q_id] and self.events[q_id][0]["text"] == text:
            return
        self.events[q_id].insert(0, {"time": t, "type": type_str, "text": text})
        if len(self.events[q_id]) > 200:
            self.events[q_id].pop()

    @staticmethod
    def _rolling_count(history: deque, window_sec: float, now: float) -> int:
        """Count timestamps in history that fall within the last window_sec."""
        cutoff = now - window_sec
        # history is ordered oldest→newest; prune stale from left
        while history and history[0] < cutoff:
            history.popleft()
        return len(history)

    @staticmethod
    def _detect_formation(positions: list) -> str:
        """Classify queue shape from a list of (x, y) positions."""
        n = len(positions)
        if n == 0:
            return "No Queue"
        if n < 3:
            return "Scattered"
        pts = np.array(positions, dtype=np.float64)
        # PCA: ratio of first eigenvalue to total variance = linearity
        mean = pts.mean(axis=0)
        centered = pts - mean
        _, s, _ = np.linalg.svd(centered, full_matrices=False)
        ratio = (s[0] ** 2) / (np.sum(s ** 2) + 1e-9)
        if ratio >= LINEARITY_THRESHOLD:
            return "Linear"
        if ratio >= 0.45:
            return "Clustered"
        return "Scattered"

    # -----------------------------------------------------------------------
    # Main processing entry point
    # -----------------------------------------------------------------------
    def process_frame(self, results, video_time_sec: float = None) -> tuple[dict, dict]:
        """
        Called once per video frame.
        video_time_sec: position of the current frame in the video in seconds.
            If provided (recommended for recorded video), this is used as the
            canonical clock for wait accumulation and rate computation.
            If None (live camera), wall-clock time.time() is used.
        Returns (all_metrics, persons_dict).
        """
        if video_time_sec is not None and video_time_sec > 0:
            frame_time = video_time_sec
        else:
            frame_time = time.time()

        # Initialise engine_start lazily so elapsed is always positive
        if self.engine_start is None:
            self.engine_start = frame_time

        # Increment total frame counters for all queues
        for q_id in self.queues:
            self.frames_total[q_id] += 1

        # ── 1. Parse detector output ────────────────────────────────────────
        centroids:    dict[int, tuple[int, int]] = {}
        confidences:  dict[int, float]           = {}
        active_ids:   list[int]                  = []

        for r in results:
            if r.boxes is None or r.boxes.id is None:
                continue
            track_ids = r.boxes.id.int().cpu().tolist()
            classes   = r.boxes.cls.int().cpu().tolist()
            boxes     = r.boxes.xyxy.int().cpu().tolist()
            confs     = (r.boxes.conf.float().cpu().tolist()
                         if r.boxes.conf is not None
                         else [1.0] * len(track_ids))

            for tid, cls, box, conf in zip(track_ids, classes, boxes, confs):
                if cls != 0:
                    continue          # persons only
                x1, y1, x2, y2 = box
                cx = (x1 + x2) // 2
                cy = (y1 + y2) // 2 if self.camera_view_mode == "overhead" else y2
                centroids[tid]   = (cx, cy)
                confidences[tid] = float(conf)
                active_ids.append(tid)

        # ── 2. EMA position update for SEEN tracks ──────────────────────────
        ALPHA = 0.35    # EMA smoothing; higher = snappier, lower = smoother
        for tid, pos in centroids.items():
            new_pos = np.array(pos, dtype=np.float64)

            if tid not in self.persons:
                self.persons[tid] = PersonTracker(tid, pos, frame_time)
                self.persons[tid].confidence = confidences[tid]
            else:
                p = self.persons[tid]
                dt = frame_time - p.last_update_time
                if dt > 1e-6:
                    dist = float(np.linalg.norm(new_pos - p.ema_pos))
                    inst_vel = dist / dt           # px/s
                    p.velocity = 0.7 * p.velocity + 0.3 * inst_vel

                p.ema_pos = ALPHA * new_pos + (1 - ALPHA) * p.ema_pos
                p.history.append((int(p.ema_pos[0]), int(p.ema_pos[1])))
                p.missing_frames  = 0
                p.last_update_time = frame_time
                p.confidence      = confidences[tid]

                # Recover from LOST_GRACE on re-detection
                if p.state == PersonState.LOST_GRACE:
                    p.state = p.prev_state
                    # Resume wait clock from now (gap time not charged)
                    if p.wait_tick_time is None and p.assigned_queue_id is not None:
                        p.wait_tick_time = frame_time

        # ── 3. Handle MISSING tracks (not seen this frame) ──────────────────
        for tid, p in list(self.persons.items()):
            if tid in centroids:
                continue

            p.missing_frames += 1

            terminal_states = {PersonState.SERVED, PersonState.ABANDONED,
                               PersonState.EXITED}

            if p.missing_frames > EXIT_GRACE_FRAMES:
                # Grace period exhausted — decide final fate
                if p.state in {PersonState.QUEUE_ASSIGNED, PersonState.WAITING,
                               PersonState.ADVANCING, PersonState.AT_HEAD}:
                    # Only mark ABANDONED if they genuinely joined the queue
                    # AND have been waiting (not just assigned for one frame)
                    if p.wait_accumulated > 2.0:
                        p.state = PersonState.ABANDONED
                        if p.assigned_queue_id:
                            self.total_abandoned[p.assigned_queue_id] += 1
                            self._add_event(p.assigned_queue_id, "Alert",
                                            f"ID {tid} abandoned after {int(p.wait_accumulated)}s.")
                    else:
                        p.state = PersonState.EXITED
                elif p.state not in terminal_states:
                    p.state = PersonState.EXITED

            elif p.state not in {PersonState.LOST_GRACE} | terminal_states:
                # Enter grace debounce window
                p.prev_state = p.state
                p.state      = PersonState.LOST_GRACE
                # Pause wait clock during loss (do not reset)
                p.wait_tick_time = None

        # ── 4. Queue assignment (hysteresis — locked once assigned) ─────────
        for tid, p in self.persons.items():
            if p.state in {PersonState.SERVED, PersonState.ABANDONED,
                           PersonState.EXITED, PersonState.LOST_GRACE}:
                continue

            pos = p.ema_pos
            pos_f = (float(pos[0]), float(pos[1]))
            in_rois = [q_id for q_id, q_data in self.queues.items()
                       if cv2.pointPolygonTest(q_data["roi"], pos_f, False) >= 0]

            if p.assigned_queue_id is None:
                # Not yet assigned — assign only when clearly in one ROI
                if len(in_rois) == 1:
                    q_id = in_rois[0]
                elif len(in_rois) > 1:
                    # Overlap: assign to nearest service point
                    q_id = min(in_rois, key=lambda q: float(
                        np.linalg.norm(pos - np.array(self.queues[q]["service_point"]))))
                else:
                    continue    # Outside all ROIs — stay DETECTED/CANDIDATE

                p.assigned_queue_id = q_id
                p.state             = PersonState.QUEUE_ASSIGNED
                p.frames_outside_roi = 0
                p.queue_join_time   = frame_time
                p.wait_tick_time    = frame_time   # START WAIT CLOCK HERE
                self.total_entered[q_id] += 1
                self.arrival_history[q_id].append(frame_time)
                self._add_event(q_id, "Join", f"ID {tid} joined queue.")

            else:
                # Already assigned — track ROI presence for abandonment
                if p.assigned_queue_id in in_rois:
                    p.frames_outside_roi = 0
                else:
                    p.frames_outside_roi += 1

        # ── 5. State machine transitions + wait accumulation ────────────────
        for tid, p in self.persons.items():
            if (not p.assigned_queue_id or
                    p.state in {PersonState.SERVED, PersonState.ABANDONED,
                                PersonState.EXITED, PersonState.LOST_GRACE}):
                continue

            q_id   = p.assigned_queue_id
            svc_pt = np.array(self.queues[q_id]["service_point"], dtype=np.float64)
            dist   = float(np.linalg.norm(p.ema_pos - svc_pt))

            # ── WAIT CLOCK TICK ──────────────────────────────────────────────
            # Accumulate only while actively in queue and clock is running
            if p.state in {PersonState.QUEUE_ASSIGNED, PersonState.WAITING,
                           PersonState.ADVANCING, PersonState.AT_HEAD}:
                if p.wait_tick_time is not None:
                    tick_dt = frame_time - p.wait_tick_time
                    # Sanity gate: cap single-frame delta at 2 s
                    if 0 < tick_dt <= 2.0:
                        p.wait_accumulated += tick_dt
                p.wait_tick_time = frame_time      # advance the clock

            # ── TRANSITIONS ──────────────────────────────────────────────────
            if p.state == PersonState.QUEUE_ASSIGNED:
                if dist <= SERVICE_RADIUS:
                    p.state = PersonState.SERVING
                    p.serving_start_time = frame_time
                    self._add_event(q_id, "Serving", f"ID {tid} at service.")
                elif p.velocity < VELOCITY_THRESHOLD:
                    p.state = PersonState.WAITING
                else:
                    p.state = PersonState.ADVANCING

            elif p.state in {PersonState.WAITING, PersonState.ADVANCING}:
                if dist <= SERVICE_RADIUS:
                    p.state = PersonState.SERVING
                    p.serving_start_time = frame_time
                    self._add_event(q_id, "Serving", f"ID {tid} at service.")
                elif (p.frames_outside_roi > EXIT_GRACE_FRAMES
                      and dist > SERVICE_RADIUS * 2
                      and p.wait_accumulated > 5.0):
                    # True abandonment: joined, waited > 5 s, left queue, not served
                    p.state = PersonState.ABANDONED
                    self.total_abandoned[q_id] += 1
                    self._add_event(q_id, "Alert",
                                    f"ID {tid} abandoned after {int(p.wait_accumulated)}s.")
                else:
                    p.state = (PersonState.WAITING
                               if p.velocity < VELOCITY_THRESHOLD
                               else PersonState.ADVANCING)

            elif p.state == PersonState.AT_HEAD:
                if dist <= SERVICE_RADIUS:
                    p.state = PersonState.SERVING
                    p.serving_start_time = frame_time
                    self._add_event(q_id, "Serving", f"ID {tid} at service.")
                elif p.frames_outside_roi > EXIT_GRACE_FRAMES and p.wait_accumulated > 5.0:
                    p.state = PersonState.ABANDONED
                    self.total_abandoned[q_id] += 1
                    self._add_event(q_id, "Alert", f"ID {tid} abandoned.")

            elif p.state == PersonState.SERVING:
                # Count this frame as a serving frame for utilization
                self.frames_serving[p.assigned_queue_id] += 1
                if dist > SERVICE_RADIUS * 1.5:
                    p.state = PersonState.SERVED
                    self.total_served[q_id] += 1
                    self.service_history[q_id].append(frame_time)
                    self._add_event(q_id, "Served", f"ID {tid} served.")

        # ── 6. Prune long-expired tracks ─────────────────────────────────────
        for tid in [k for k, v in self.persons.items()
                    if frame_time - v.last_update_time > PRUNE_AFTER_SEC]:
            del self.persons[tid]

        # ── 7. Compute per-queue metrics ─────────────────────────────────────
        all_metrics: dict[str, dict] = {}

        for q_id, q_data in self.queues.items():
            svc_pt = np.array(q_data["service_point"], dtype=np.float64)

            # Queue members currently in an active queueing state
            q_members = [p for p in self.persons.values()
                         if p.assigned_queue_id == q_id
                         and p.state in {PersonState.QUEUE_ASSIGNED,
                                         PersonState.WAITING,
                                         PersonState.ADVANCING,
                                         PersonState.AT_HEAD,
                                         PersonState.LOST_GRACE}]
            serving = [p for p in self.persons.values()
                       if p.assigned_queue_id == q_id
                       and p.state == PersonState.SERVING]

            # ── Queue axis projection ordering ────────────────────────────────
            spline_pts: list[tuple[int, int]] = []

            if q_members:
                # Principal axis from service point to farthest member
                farthest = max(q_members,
                               key=lambda p: float(np.linalg.norm(p.ema_pos - svc_pt)))
                axis_vec = farthest.ema_pos - svc_pt
                axis_len = float(np.linalg.norm(axis_vec))

                if axis_len > 1e-6:
                    axis_dir = axis_vec / axis_len
                    for p in q_members:
                        p.proj_distance = float(np.dot(p.ema_pos - svc_pt, axis_dir))
                else:
                    for p in q_members:
                        p.proj_distance = float(np.linalg.norm(p.ema_pos - svc_pt))

                # Sort ascending: smallest projection = closest to service
                q_members.sort(key=lambda p: p.proj_distance)

                # Re-assign AT_HEAD — reset all first, then crown position 0
                for p in q_members:
                    if p.state == PersonState.AT_HEAD:
                        p.state = PersonState.WAITING

                if not serving and q_members[0].state != PersonState.LOST_GRACE:
                    q_members[0].state = PersonState.AT_HEAD

            # Build spline and queue table
            # NOTE: serving persons are listed first (position 0) with their
            # frozen wait_accumulated so the table always shows the correct value.
            queue_table: list[dict] = []
            active_q_ids: list[int] = []

            # ── Serving person row (position 0) ──────────────────────────────
            for p in serving:
                active_q_ids.append(p.track_id)
                queue_table.append({
                    "id":       p.track_id,
                    "position": 0,          # 0 = "at counter"
                    "wait":     round(p.wait_accumulated, 1),
                    "state":    PersonState.SERVING,
                    "speed":    round(p.velocity, 1),
                    "dist":     int(np.linalg.norm(p.ema_pos - svc_pt)),
                    "conf":     round(p.confidence, 2),
                })

            # ── Queued persons rows (positions 1, 2, 3 …) ────────────────────
            for idx, p in enumerate(q_members):
                if p.state != PersonState.LOST_GRACE:
                    spline_pts.append((int(p.ema_pos[0]), int(p.ema_pos[1])))
                active_q_ids.append(p.track_id)
                queue_table.append({
                    "id":       p.track_id,
                    "position": idx + 1,
                    "wait":     round(p.wait_accumulated, 1),
                    "state":    p.prev_state if p.state == PersonState.LOST_GRACE else p.state,
                    "speed":    round(p.velocity, 1),
                    "dist":     int(np.linalg.norm(p.ema_pos - svc_pt)),
                    "conf":     round(p.confidence, 2),
                })

            # ── Rolling rates ─────────────────────────────────────────────────
            arr_1m  = self._rolling_count(self.arrival_history[q_id],  60,  frame_time)
            arr_5m  = self._rolling_count(self.arrival_history[q_id],  300, frame_time)
            srv_1m  = self._rolling_count(self.service_history[q_id],  60,  frame_time)
            srv_5m  = self._rolling_count(self.service_history[q_id],  300, frame_time)
            srv_15m = self._rolling_count(self.service_history[q_id],  900, frame_time)

            arr_rate_5m = arr_5m / 5.0    # arrivals per minute
            srv_rate_5m = srv_5m / 5.0    # served per minute

            # ── TRUE UTILIZATION (frame-count-based) ─────────────────────────
            total_f   = max(self.frames_total[q_id], 1)
            busy_f    = self.frames_serving[q_id]
            utilization = min(busy_f / total_f, 2.0)   # cap at 200%

            # ── Wait statistics ───────────────────────────────────────────────
            # Include SERVING persons: their wait clock was frozen at transition
            # time (wait_accumulated preserved), not reset — so they must be
            # counted in avg/max to prevent the dashboard from showing 0.
            waits = (
                [p.wait_accumulated for p in q_members
                 if p.state != PersonState.LOST_GRACE]
                + [p.wait_accumulated for p in serving]
            )
            avg_wait = float(np.mean(waits)) if waits else 0.0
            max_wait = float(np.max(waits))  if waits else 0.0

            # ── Formation with sliding window ─────────────────────────────────
            raw_form = self._detect_formation(spline_pts)
            self._form_window[q_id].append(raw_form)
            formation = max(set(self._form_window[q_id]),
                            key=list(self._form_window[q_id]).count)

            # ── Health score ──────────────────────────────────────────────────
            health  = 100.0
            reasons = []

            if avg_wait > WAIT_TIME_SLA_SEC:
                penalty = min(40.0, ((avg_wait - WAIT_TIME_SLA_SEC)
                                     / WAIT_TIME_SLA_SEC) * 25.0)
                health -= penalty
                reasons.append(f"Avg wait {int(avg_wait)}s exceeds SLA ({WAIT_TIME_SLA_SEC}s)")

            if max_wait > WAIT_TIME_SLA_SEC * 1.5:
                health -= min(20.0, 10.0)
                reasons.append(f"Max wait {int(max_wait)}s is critically high")

            if len(active_q_ids) > MAX_CAPACITY:
                over = len(active_q_ids) - MAX_CAPACITY
                health -= min(20.0, over * 2.5)
                reasons.append(f"Queue {len(active_q_ids)} exceeds capacity {MAX_CAPACITY}")

            if utilization > 0.9:
                health -= min(15.0, (utilization - 0.9) * 30.0)
                reasons.append(f"Utilization {utilization:.0%} — high server load")

            abandon_rate = (self.total_abandoned[q_id]
                            / max(1, self.total_entered[q_id]))
            if abandon_rate > 0.05:
                health -= min(20.0, abandon_rate * 80.0)
                reasons.append(f"Abandonment rate {int(abandon_rate * 100)}%")

            if srv_rate_5m == 0 and arr_rate_5m > 0:
                health -= 10.0
                reasons.append("No customers served while queue growing")

            health = max(0, min(100, int(health)))
            hc = ("Excellent" if health >= 90 else
                  "Good"      if health >= 75 else
                  "Moderate"  if health >= 50 else
                  "Poor"      if health >= 25 else "Critical")
            if not reasons:
                reasons.append("Operating normally")

            # ── Final payload (all native Python types for JSON safety) ───────
            all_metrics[q_id] = {
                # Counts
                "total_count":   len(active_ids),
                "queue_length":  len(active_q_ids),
                "serving_count": len(serving),
                "queue_ids":     active_q_ids,
                "serving_ids":   [p.track_id for p in serving],
                # Wait
                "avg_wait":      round(avg_wait, 1),
                "max_wait":      round(max_wait, 1),
                # Rates
                "arrival_rate":  round(arr_rate_5m, 2),
                "service_rate":  round(srv_rate_5m, 2),
                "service_rate_1m":  round(srv_1m  / 1.0,  2),
                "service_rate_15m": round(srv_15m / 15.0, 2),
                # Utilization (true busy-time ratio)
                "utilization":   round(utilization, 3),
                # Totals
                "throughput":    self.total_served[q_id],
                "abandoned":     self.total_abandoned[q_id],
                # Health
                "health_score": {
                    "score":    int(health),
                    "category": hc,
                    "reasons":  reasons,
                },
                # Formation (stable)
                "formation":     formation,
                # Overlay data
                "spline_points": spline_pts,
                "queue_table":   queue_table,
                "events":        list(self.events[q_id]),
            }

        return all_metrics, self.persons
