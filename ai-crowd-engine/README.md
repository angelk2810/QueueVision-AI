# QueueVision AI — Python Engine

> **Enterprise Queue Intelligence Platform**  
> Real-time people detection, multi-object tracking, and queue analytics engine.

---

## Table of Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Pipeline Design](#pipeline-design)
4. [Directory Structure](#directory-structure)
5. [Configuration](#configuration)
6. [State Machine](#state-machine)
7. [Analytics Engine](#analytics-engine)
8. [Video Overlay](#video-overlay)
9. [Streaming & API](#streaming--api)
10. [Performance](#performance)
11. [Installation](#installation)
12. [Usage](#usage)
13. [Operator vs Debug Mode](#operator-vs-debug-mode)
14. [Metrics Reference](#metrics-reference)
15. [Known Limitations](#known-limitations)

---

## Overview

The Python engine is the core AI backend of QueueVision. It ingests a video stream (file or RTSP), detects and tracks people using YOLOv8 + ByteTrack, and computes a full set of operational queue metrics in real time. Processed frames and analytics are pushed to a Node.js backend via HTTP POST, which relays them to the React dashboard over Socket.IO.

```
Video Source  →  Python AI Engine  →  Node.js Backend  →  React Dashboard
```

---

## Architecture

The engine uses a **4-thread producer-consumer pipeline** with bounded queues. Slow consumers never block fast producers. Stale frames are discarded so the system always operates on the newest input.

```
┌─────────────────────────────────────────────────────────────────┐
│                     Python AI Engine                            │
│                                                                 │
│  Thread 1 [Capture]   cap.read()                                │
│       │                  ↓                                      │
│       └──────→  [FrameQueue  maxsize=2]  ←── drops stale frames │
│                          ↓                                      │
│  Thread 2 [Inference] YOLO + ByteTrack                          │
│       │                  ↓                                      │
│       └──────→  [ResultsQueue  maxsize=2]                       │
│                          ↓                                      │
│  Thread 3 [Analytics] Engine + Overlay                          │
│       │    ├─── POSTs analytics  @  2 Hz                        │
│       └──────→  [AnnotatedQueue  maxsize=3]                     │
│                          ↓                                      │
│  Thread 4 [Streamer]  JPEG Encode + HTTP POST  @ 12 FPS         │
│                                                                 │
│  Main Thread: PerfStats reporter + graceful shutdown            │
└─────────────────────────────────────────────────────────────────┘
```

### Why Bounded Queues?

Each queue has a hard `maxsize`. When a queue is full, `_put_nowait_drop()` discards the **oldest** item before inserting the new one. This implements **newest-frame semantics** — the system always acts on the most recent data, never accumulating a stale backlog.

---

## Pipeline Design

| Stage | Thread | Rate | Description |
|-------|--------|------|-------------|
| **Capture** | Thread 1 | Max hardware speed | `cv2.VideoCapture.read()` loop |
| **Inference** | Thread 2 | GPU/CPU bound | YOLOv8m tracking at `imgsz=960` |
| **Analytics + Overlay** | Thread 3 | Inference-limited | Engine processes results, draws overlay |
| **Stream** | Thread 4 | 12 FPS target | JPEG encode → HTTP POST to backend |
| **Analytics POST** | Thread 3 | 2 Hz | Full metrics payload, separate from video |

### Frame Drop Strategy

```
Capture produces frames  →  [FrameQueue, cap=2]
                                  ↓
                        Inference always reads
                        the NEWEST frame.
                        Intermediate frames
                        are silently discarded.
```

This ensures inference latency never causes dashboard lag.

---

## Directory Structure

```
ai-crowd-engine/
│
├── main.py                     # Pipeline entry point — 4-thread engine
├── config.py                   # All configuration constants
├── requirements.txt
│
├── pipeline/
│   └── detector.py             # YOLOv8 + ByteTrack wrapper
│
├── analytics/
│   └── global_engine.py        # Queue state machine + all metrics
│
├── utils/
│   └── streamer.py             # HTTP POST client + mode polling
│
├── bytetrack_override.yaml     # Custom ByteTrack parameters
├── botsort_override.yaml       # Alternative tracker (not default)
│
└── yolov8m.pt                  # Detection model weights
```

---

## Configuration

All tunable parameters live in [`config.py`](config.py).

### Camera

| Parameter | Default | Description |
|-----------|---------|-------------|
| `CAMERA_VIEW_MODE` | `"overhead"` | `"overhead"` (centroid) or `"angled"` (foot proxy) |

### Detection & Tracking

| Parameter | Default | Description |
|-----------|---------|-------------|
| `MODEL_PATH` | `yolov8m.pt` | YOLO weights file |
| `DETECTION_CONF` | `0.10` | Minimum detection confidence |
| `INFERENCE_IMGSZ` | `960` | YOLO input resolution (px) |

> **Performance note:** `imgsz=960` delivers ~40% faster inference than `1280` with negligible accuracy loss for queue tracking. Use `1280` only if small head blobs are being missed from high-altitude cameras.

### Display

| Parameter | Default | Description |
|-----------|---------|-------------|
| `DISPLAY_WIDTH` | `960` | Output frame width (height auto-scaled) |

### Queue Layout

Each counter is defined as a named entry in `QUEUES`. Coordinates are in **display-space** pixels (relative to `DISPLAY_WIDTH`).

```python
QUEUES = {
    "Counter 1": {
        "roi": np.array([[100,100],[460,100],[460,500],[100,500]], np.int32),
        "service_point": (280, 140)   # must be INSIDE the ROI
    },
    "Counter 2": {
        "roi": np.array([[500,100],[860,100],[860,500],[500,500]], np.int32),
        "service_point": (680, 140)
    }
}
```

> ⚠️ **`service_point` must lie inside its ROI polygon.** If it falls outside, no one will ever be detected as SERVING and throughput will remain 0.

### State Machine Thresholds

| Parameter | Default | Description |
|-----------|---------|-------------|
| `EXIT_GRACE_FRAMES` | `45` | Frames (~1.5 s) a track can vanish before exit is declared |
| `SERVICE_RADIUS` | `80` | Pixels from service_point to trigger SERVING state |
| `VELOCITY_THRESHOLD` | `2.0` | px/frame below which a person is classified WAITING |
| `VELOCITY_WINDOW` | `10` | Rolling frames for velocity smoothing |

### Analytics Thresholds

| Parameter | Default | Description |
|-----------|---------|-------------|
| `WAIT_TIME_SLA_SEC` | `180` | Target max wait (3 min). Violations penalise health score |
| `SERVICE_TIME_SLA_SEC` | `60` | Target avg service time (1 min) |
| `MAX_CAPACITY` | `8` | Target max queue depth |
| `QUEUE_LENGTH_THRESHOLD` | `5` | Alert threshold |
| `WAIT_TIME_THRESHOLD_SEC` | `600` | Alert threshold (10 min) |

---

## State Machine

Each tracked person moves through a deterministic lifecycle:

```
DETECTED
    │
    │  (centroid enters ROI for N consecutive frames)
    ▼
QUEUE_CANDIDATE
    │
    │  (confirmed — wait clock STARTS)
    ▼
QUEUE_ASSIGNED
    │
    ├─ velocity < VELOCITY_THRESHOLD ──→  WAITING
    │
    └─ velocity ≥ VELOCITY_THRESHOLD ──→  ADVANCING
              │
              ▼ (both converge when position == head of queue)
           AT_HEAD
              │
              │  (enters SERVICE_RADIUS of service_point)
              ▼
           SERVING  ──── utilization frame counted
              │
              │  (leaves SERVICE_RADIUS * 1.5 hysteresis band)
              ▼
           SERVED  ──── throughput++
              │
              ▼
           EXITED  ──── pruned after PRUNE_AFTER_SEC

WAITING / ADVANCING / AT_HEAD
    │
    ├─ disappears < EXIT_GRACE_FRAMES  →  LOST_GRACE  (wait clock PAUSED, not reset)
    │       │
    │       └─ reappears              →  restored previous state
    │
    └─ disappears ≥ EXIT_GRACE_FRAMES AND wait > 5s  →  ABANDONED
```

### State Transition Rules

| Transition | Condition |
|-----------|-----------|
| `DETECTED → QUEUE_CANDIDATE` | Centroid inside ROI for `N` consecutive frames |
| `QUEUE_CANDIDATE → QUEUE_ASSIGNED` | Confirmation lock acquired |
| `QUEUE_ASSIGNED → WAITING` | `velocity < VELOCITY_THRESHOLD` |
| `QUEUE_ASSIGNED → ADVANCING` | `velocity ≥ VELOCITY_THRESHOLD` |
| `WAITING ↔ ADVANCING` | Velocity crosses threshold |
| `* → AT_HEAD` | `position == 0` and no one currently SERVING |
| `AT_HEAD → SERVING` | `dist(centroid, service_point) < SERVICE_RADIUS` |
| `SERVING → SERVED` | `dist > SERVICE_RADIUS * 1.5` |
| `* → LOST_GRACE` | Track missing for `< EXIT_GRACE_FRAMES` |
| `LOST_GRACE → prev_state` | Track re-identified |
| `LOST_GRACE → ABANDONED` | Missing `≥ EXIT_GRACE_FRAMES` AND `wait_accumulated > 5s` |

---

## Analytics Engine

**File:** [`analytics/global_engine.py`](analytics/global_engine.py)

All metrics are derived from actual state transitions. Nothing is estimated or hardcoded.

### Metrics Computed Per Counter

| Metric | Formula |
|--------|---------|
| `queue_length` | Count of persons in `{WAITING, ADVANCING, AT_HEAD}` |
| `serving_count` | Count of persons in `SERVING` |
| `avg_wait` | Mean of `wait_accumulated` for all in-queue persons |
| `max_wait` | Max of `wait_accumulated` for all in-queue persons |
| `arrival_rate` | `count(arrivals in last 60s) / 1` (per minute) |
| `service_rate` | `count(SERVED events in last 300s) / 5` (per minute) |
| `throughput` | Cumulative count of SERVED persons |
| `abandoned` | Cumulative count of ABANDONED persons |
| `utilization` | `frames_serving / frames_total` (capped at 2.0) |

### Wait Time Clock

```
w(t) = Σ Δt_i

  where Δt_i = video_time(frame_i) − video_time(frame_{i−1})

  Incremented:  state ∈ {QUEUE_ASSIGNED, WAITING, ADVANCING, AT_HEAD}
  Paused:       state = LOST_GRACE
  Stopped:      state ∈ {SERVING, SERVED, ABANDONED, EXITED}
```

> ⚠️ **Video time, not wall-clock time.** The engine uses `cap.get(CAP_PROP_POS_MSEC)` so wait timers are accurate for both recorded video and live RTSP feeds.

### Health Score

```
H = 100
H -= min(40, (avg_wait − SLA) / SLA × 25)     if avg_wait > WAIT_SLA
H -= min(10, 10)                                if max_wait > SLA × 1.5
H -= min(20, (queue_len − MAX_CAP) × 2.5)      if queue_len > MAX_CAP
H -= min(15, (utilization − 0.9) × 30)         if utilization > 0.9
H -= min(20, abandon_rate × 80)                 if abandon_rate > 5%
H -= 10                                         if service_rate == 0 and arrival_rate > 0
H = clamp(H, 0, 100)
```

| Score | Category |
|-------|----------|
| 75–100 | Excellent |
| 50–74 | Good |
| 25–49 | Moderate |
| 0–24 | Critical |

### Formation Detection (PCA)

```python
ratio = s[0]² / Σ(s²)     # s = singular values of centroid matrix

ratio ≥ 0.70  →  "Linear"
ratio ≥ 0.45  →  "Clustered"
else          →  "Scattered"
```

Result is smoothed with a **15-frame sliding-window majority vote** to prevent per-frame flickering.

---

## Video Overlay

**File:** [`main.py`](main.py) — `draw_overlay()`

### Operator Mode (default)

| Element | What is Shown |
|---------|--------------|
| ROI boundary | Dim outline per counter |
| Service zone | Small circle + "Ctr N" label |
| Queue arrow | Subtle directional from tail to head |
| Bounding box | Color-coded by counter / state |
| Label pill | `Counter N #position` + state badge (`WAIT` / `MOVE` / `SERV`) |
| Bottom bar | FPS · Tracked count · Video time · Clock |

### Debug Mode

All Operator elements plus:

| Element | What is Added |
|---------|--------------|
| Label pill | Tracking ID (`ID15`) prepended |
| Velocity tick | Arrow rendered for fast-moving persons |
| Top-left HUD | Per-counter queue length, serving, avg wait, health |

### Color Coding

| Color | Meaning |
|-------|---------|
| 🔵 Blue | Counter 1 assigned |
| 🟢 Green | Counter 2 assigned |
| ⚫ Grey | Unassigned (not yet in any queue) |
| 🔴 Red | Abandoned |
| 🟣 Purple | Currently Serving |

---

## Streaming & API

**File:** [`utils/streamer.py`](utils/streamer.py)

### `send_data(location, data_payload, frame_normal=None)`

Sends full analytics metrics + optional video frame. Used by the Analytics thread at **2 Hz**.

### `send_frame_only(location, encoded_frame)`

Lightweight path — sends **only** the Base64-encoded JPEG frame. No analytics JSON. Used by the Streamer thread at **12 FPS**. This decouples video refresh from analytics update rate.

### `_poll_mode()`

Background daemon thread that polls `GET /api/ai/mode` every second. Updates `self.mode` (`"operator"` or `"debug"`), which `main.py` reads to control overlay drawing.

### Payload Structure (Analytics)

```json
{
  "location": "TestLoc - Counter 1",
  "queue_length": 5,
  "serving_count": 1,
  "avg_wait": 47.3,
  "max_wait": 112.0,
  "arrival_rate": 2.4,
  "service_rate": 1.2,
  "utilization": 0.83,
  "throughput": 14,
  "abandoned": 1,
  "health_score": {
    "score": 82,
    "category": "Good",
    "reasons": ["Queue stable", "Wait below SLA"]
  },
  "formation": "Linear",
  "queue_table": [
    { "id": 12, "position": 1, "state": "WAITING", "wait": 47.3,
      "speed": 1.2, "dist": 230, "conf": 0.87 }
  ],
  "events": [
    { "type": "JOIN", "time": "14:32:11", "text": "Person joined Counter 1" }
  ],
  "spline_points": [[280, 420], [280, 350], [280, 280]]
}
```

---

## Performance

### Per-Stage Timing Budget (Target)

| Stage | Budget |
|-------|--------|
| Frame capture | < 5 ms |
| YOLO inference (`imgsz=960`) | 40–120 ms (GPU/CPU) |
| Analytics engine | < 10 ms |
| Overlay rendering | < 15 ms |
| JPEG encoding | < 10 ms |
| HTTP POST (async) | Non-blocking |

### Console Performance Report

Every 5 seconds the main thread prints:

```
[PERF] Capture 2.1ms | Infer 67.3ms | Analytics 8.4ms | Overlay 9.1ms |
       Encode 7.2ms | Stream 0.8ms | FPS cap=29.8 inf=12.1 str=12.0 | Dropped=143
```

| Field | Meaning |
|-------|---------|
| `Capture` | Rolling avg time for `cap.read()` |
| `Infer` | Rolling avg YOLO+ByteTrack time |
| `Analytics` | Rolling avg engine processing time |
| `Overlay` | Rolling avg overlay draw time |
| `Encode` | Rolling avg JPEG + Base64 time |
| `Stream` | Rolling avg HTTP POST dispatch time |
| `FPS cap` | Capture thread throughput |
| `FPS inf` | Inference thread throughput |
| `FPS str` | Streaming thread throughput |
| `Dropped` | Cumulative stale frames discarded |

---

## Installation

```powershell
# Create virtual environment
python -m venv venv
.\venv\Scripts\Activate.ps1

# Install dependencies
pip install -r requirements.txt
```

**`requirements.txt`**

```
ultralytics
opencv-python
numpy
requests
lapx
scipy
```

> `lapx` is required by ByteTrack for the Hungarian algorithm (linear assignment). Missing it causes a silent fallback or crash in some ultralytics versions.

---

## Usage

```powershell
python main.py <LocationName> <VideoFile>

# Examples
python main.py "Bank Branch A" video.mp4
python main.py "Airport Gate 12" rtsp://192.168.1.100/stream
python main.py "TestLoc" 0    # webcam index 0
```

The engine will:
1. Load the YOLO model
2. Start 4 pipeline threads
3. Stream to `http://localhost:5000/api/ai/crowd-data`
4. Print per-counter metrics and a `[PERF]` line every 5 seconds
5. Shut down cleanly on `Ctrl+C`

---

## Operator vs Debug Mode

The active mode is controlled by the React dashboard toggle and stored on the Node.js backend at `GET/POST /api/ai/mode`. The Python engine polls this endpoint every second and adjusts the video overlay accordingly — **no restart required**.

| Feature | Operator | Debug |
|---------|----------|-------|
| Bounding boxes | ✅ | ✅ |
| Position + state badge | ✅ | ✅ |
| Tracking ID on label | ❌ | ✅ |
| Velocity vectors | ❌ | ✅ |
| HUD panel (top-left) | ❌ | ✅ |
| Bottom status bar | ✅ | ✅ |

---

## Metrics Reference

| Metric | Type | Unit | Description |
|--------|------|------|-------------|
| `queue_length` | int | persons | People actively waiting |
| `serving_count` | int | persons | People at service point |
| `avg_wait` | float | seconds | Mean wait of current queue |
| `max_wait` | float | seconds | Longest current wait |
| `arrival_rate` | float | /min | 1-minute rolling arrival rate |
| `service_rate` | float | /min | 5-minute rolling service rate |
| `utilization` | float | ratio | `frames_serving / frames_total` |
| `throughput` | int | persons | Cumulative persons fully served |
| `abandoned` | int | persons | Cumulative persons who left the queue |
| `health_score.score` | int | 0–100 | Composite queue health |
| `health_score.category` | str | — | Excellent / Good / Moderate / Critical |
| `formation` | str | — | Linear / Clustered / Scattered |

---

## Known Limitations

| Limitation | Notes |
|-----------|-------|
| No cross-camera re-identification | ByteTrack tracks within one camera view only |
| ROI coordinates are display-space | Must be recalibrated when `DISPLAY_WIDTH` changes |
| Service rate is 0 for first 5 minutes | Expected — no one has completed service yet |
| Wait time is video-time for recordings | On live RTSP, it will correctly reflect real elapsed time |
| ByteTrack ID switches on heavy occlusion | `track_buffer=60` mitigates this but cannot eliminate it |
| No GPU enforcement | Engine uses GPU automatically if CUDA is available via PyTorch |
