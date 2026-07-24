# Architecture Overview

QueueVision AI uses a modern, modular architecture optimized for queue analytics.

## Data Flow Pipeline
1. **Video Ingestion:** `cv2` captures the stream.
2. **Detection & Tracking:** `ultralytics YOLOv8` coupled with ByteTrack (`lapx`) identifies and tracks persons across frames.
3. **Queue Analytics:** `QueueManager` evaluates tracked bounding boxes against a defined Region of Interest (ROI polygon). It tracks entry/exit times to calculate real-time wait times and throughput.
4. **Data Streaming:** `Streamer` pushes metrics and base64-encoded visual frames to the backend via HTTP POST.
5. **Backend Processing:** Node.js/Express evaluates thresholds, computes health scores, and broadcasts to clients via Socket.IO.
6. **Dashboard:** A React-based glassmorphism dashboard subscribes to real-time events and visualizes queue KPIs (Length, Wait Time, Throughput, Health).
