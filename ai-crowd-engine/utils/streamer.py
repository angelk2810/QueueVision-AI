import base64
import requests
import cv2
import threading
import numpy as np
import time


def sanitize_payload(obj):
    if isinstance(obj, dict):
        return {k: sanitize_payload(v) for k, v in obj.items()}
    elif isinstance(obj, list) or isinstance(obj, tuple):
        return [sanitize_payload(v) for v in obj]
    elif isinstance(obj, np.ndarray):
        return sanitize_payload(obj.tolist())
    elif isinstance(obj, np.generic):
        return obj.item()
    return obj

class Streamer:
    def __init__(self, backend_url="http://localhost:5000/api/ai/crowd-data"):
        self.backend_url = backend_url
        self.mode = "operator"
        
        # Determine mode endpoint from data endpoint
        self.mode_url = backend_url.replace("/crowd-data", "/mode")
        
        # Start mode poller
        threading.Thread(target=self._poll_mode, daemon=True).start()

    def _poll_mode(self):
        """Poll the backend for the current UI mode (operator or debug)."""
        while True:
            try:
                resp = requests.get(self.mode_url, timeout=2)
                if resp.status_code == 200:
                    self.mode = resp.json().get("mode", "operator")
            except Exception:
                pass
            time.sleep(1.0)

    def encode_frame(self, frame):
        """Encodes frame to base64 JPEG"""
        _, buffer = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 60])
        return base64.b64encode(buffer).decode('utf-8')

    def _post_payload(self, payload):
        """Send payload in a background thread."""
        try:
            requests.post(self.backend_url, json=payload, timeout=5)
        except Exception as e:
            print(f"[WARN] Backend POST failed: {e}")

    def send_data(self, location, data_payload, frame_normal=None):
        """
        Sends queue metrics and optional frame to the backend API.
        Non-blocking: fires the HTTP POST in a daemon thread so the main
        detection loop is not throttled by network latency.
        """
        payload = {
            "location": location,
            **sanitize_payload(data_payload)
        }

        if frame_normal is not None:
            if isinstance(frame_normal, str):
                payload["frame_normal"] = frame_normal
            else:
                payload["frame_normal"] = self.encode_frame(frame_normal)
                
            # DEBUG LOG
            # print(f"[Streamer] Payload size: {len(payload['frame_normal']) / 1024:.1f} KB")

        thread = threading.Thread(
            target=self._post_payload, args=(payload,), daemon=True)
        thread.start()

    def send_frame_only(self, location: str, encoded_frame: str):
        """
        Lightweight path — posts only the annotated video frame.
        Does NOT include analytics metrics. Used by the stream thread
        to decouple video FPS from analytics update rate.
        """
        payload = {
            "location": location,
            "frame_normal": encoded_frame,
        }
        thread = threading.Thread(
            target=self._post_payload, args=(payload,), daemon=True)
        thread.start()
