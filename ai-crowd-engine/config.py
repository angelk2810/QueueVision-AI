# Configuration file for QueueVision AI
import numpy as np

# =============================================================================
# Camera View Mode
# =============================================================================
# "overhead" — nadir/top-down: uses bounding-box centroid as ground-truth point
# "angled"  — eye-level/CCTV: uses bottom-center (feet proxy) as ground-truth point
CAMERA_VIEW_MODE = "overhead"

# =============================================================================
# Detection / Model
# =============================================================================
# Model weights path — swap to a head-detection checkpoint for overhead if needed
MODEL_PATH = "yolov8m.pt"

# Detection confidence threshold (0.25 matches BotSort's track_high_thresh;
# 0.15 was tuned for full-body and generates false positives on head-only)
DETECTION_CONF = 0.10

# YOLO inference resolution — 960 is the best speed/accuracy tradeoff for
# queue tracking (heads/torsos visible). 1280 adds ~40% latency for marginal gain.
INFERENCE_IMGSZ = 960

# =============================================================================
# Display
# =============================================================================
# Output width — frames are resized to this width preserving aspect ratio.
# All ROI coordinates are defined relative to this display space.
DISPLAY_WIDTH = 960

# =============================================================================
# Queue Configurations (in display-space coordinates)
# =============================================================================
# Define multiple queues to be tracked simultaneously. 
# For a 960-wide frame, these ROIs represent two distinct lanes.
QUEUES = {
    "Counter 1": {
        "roi": np.array([
            [100, 100],
            [460, 100],
            [460, 500],
            [100, 500]
        ], np.int32),
        # Service point is INSIDE the ROI, near the top (head of queue)
        "service_point": (280, 140)
    },
    "Counter 2": {
        "roi": np.array([
            [500, 100],
            [860, 100],
            [860, 500],
            [500, 500]
        ], np.int32),
        # Service point is INSIDE the ROI, near the top (head of queue)
        "service_point": (680, 140)
    }
}

# =============================================================================
# Tracking Robustness
# =============================================================================
EXIT_GRACE_FRAMES = 45       # frames a track can be missing before declaring exit (~1.5s at 30fps)
MAX_MERGE_DIST = 50          # pixels — merge threshold for probable ID-switch
PRUNE_AFTER_SEC = 300        # seconds — prune exited tracks older than this

# =============================================================================
# Queue Formation Detection
# =============================================================================
MIN_QUEUE_PERSONS = 3        # minimum people to evaluate queue structure
MAX_CHAIN_GAP = 80           # max pixel distance between consecutive queue members
LINEARITY_THRESHOLD = 0.70   # PCA explained variance ratio to declare linear queue

# =============================================================================
# Queue Alert Thresholds
# =============================================================================
QUEUE_LENGTH_THRESHOLD = 5   # Persons
WAIT_TIME_THRESHOLD_SEC = 600  # 10 minutes

# =============================================================================
# State Machine & Analytics Constants
# =============================================================================
SERVICE_RADIUS = 80                  # Pixels — distance to be considered "SERVING"
VELOCITY_WINDOW = 10                 # Frames to compute rolling velocity
VELOCITY_THRESHOLD = 2.0             # Pixels/frame — below this, person is WAITING
WAIT_TIME_SLA_SEC = 180              # Target maximum wait time (3 minutes)
SERVICE_TIME_SLA_SEC = 60            # Target average service time (1 minute)
MAX_CAPACITY = 8                     # Target maximum queue length
ABANDONMENT_DISTANCE = 150           # Distance from queue before marked LOST
