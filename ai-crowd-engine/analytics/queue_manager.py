import cv2
import numpy as np
import time
from config import (EXIT_GRACE_FRAMES, MAX_MERGE_DIST, PRUNE_AFTER_SEC,
                    MIN_QUEUE_PERSONS, MAX_CHAIN_GAP, LINEARITY_THRESHOLD,
                    SERVICE_RADIUS, VELOCITY_WINDOW, VELOCITY_THRESHOLD,
                    WAIT_TIME_SLA_SEC, SERVICE_TIME_SLA_SEC, MAX_CAPACITY, ABANDONMENT_DISTANCE)

class QueueManager:
    def __init__(self, roi_polygon, service_point, camera_view_mode="overhead"):
        self.roi_polygon = roi_polygon
        self.service_point = service_point
        self.camera_view_mode = camera_view_mode
        self.tracked_persons = {}  
        self.start_time = time.time()
        self.events = []
        self.missing_frames = {}
        
        # Analytics counters
        self.total_entered = 0
        self.total_served = 0
        self.total_abandoned = 0
        self.occupancy_history = []
        self.peak_occupancy = 0
        
        # Rates
        self.arrival_history = []  # List of entry timestamps
        self.service_history = []  # List of service completion timestamps
        
    def _add_event(self, type_str, text):
        t = time.strftime("%H:%M:%S")
        self.events.insert(0, {"time": t, "type": type_str, "text": text})
        if len(self.events) > 100:
            self.events.pop()

    def _compute_ground_point(self, x1, y1, x2, y2):
        cx = (x1 + x2) // 2
        if self.camera_view_mode == "overhead":
            cy = (y1 + y2) // 2
        else:
            cy = y2
        return cx, cy

    def _update_rates(self, current_time):
        # Keep last 5 minutes for rate calculations
        cutoff = current_time - 300
        self.arrival_history = [t for t in self.arrival_history if t > cutoff]
        self.service_history = [t for t in self.service_history if t > cutoff]
        
        arrival_rate = len(self.arrival_history) / 5.0 # per minute
        service_rate = len(self.service_history) / 5.0 # per minute
        utilization = arrival_rate / service_rate if service_rate > 0 else (arrival_rate if arrival_rate > 0 else 0)
        
        return arrival_rate, service_rate, utilization

    def _analyze_formation(self, centroids_dict):
        if len(centroids_dict) < MIN_QUEUE_PERSONS:
            return "Scattered", 0.0, list(centroids_dict.keys()), []

        ids = list(centroids_dict.keys())
        points = np.array([centroids_dict[tid] for tid in ids], dtype=np.float64)
        
        centered = points - points.mean(axis=0)
        cov = np.cov(centered.T)
        
        if cov.shape == (2, 2):
            eigenvalues, eigenvectors = np.linalg.eigh(cov)
            total = eigenvalues.sum()
            explained_ratio = eigenvalues[-1] / total if total > 0 else 0
            principal_axis = eigenvectors[:, -1]
        else:
            explained_ratio = 1.0
            principal_axis = np.array([1, 0])

        projections = centered @ principal_axis
        order_indices = np.argsort(projections)
        
        # Check distance to service point to orient the queue
        head_id = ids[order_indices[0]]
        tail_id = ids[order_indices[-1]]
        dist_head = np.linalg.norm(np.array(centroids_dict[head_id]) - np.array(self.service_point))
        dist_tail = np.linalg.norm(np.array(centroids_dict[tail_id]) - np.array(self.service_point))
        
        if dist_tail < dist_head:
            order_indices = order_indices[::-1] # Reverse order so index 0 is closest to service point
            
        queue_order = [ids[i] for i in order_indices]
        spline_points = [centroids_dict[tid] for tid in queue_order]
        
        # Formation classification
        formation = "Scattered"
        confidence = 0.0
        
        if explained_ratio >= LINEARITY_THRESHOLD:
            formation = "Single Line"
            confidence = explained_ratio
        else:
            # Check density for Cluster
            distances = np.linalg.norm(points[:, None] - points, axis=-1)
            mean_dist = np.mean(distances)
            if mean_dist < MAX_CHAIN_GAP * 1.5:
                formation = "Cluster"
                confidence = 0.8
            else:
                # Try polynomial fit for Snake Queue
                try:
                    x = points[:, 0]
                    y = points[:, 1]
                    z = np.polyfit(x, y, 3)
                    p = np.poly1d(z)
                    residuals = np.sum((p(x) - y)**2)
                    if residuals < 5000: # Arbitrary threshold for good fit
                        formation = "Snake Queue"
                        confidence = 0.85
                    else:
                        formation = "Scattered"
                        confidence = 0.5
                except:
                    formation = "Scattered"
                    confidence = 0.5
                    
        return formation, float(confidence), queue_order, spline_points

    def process_frame(self, results):
        current_time = time.time()
        centroids = {}
        active_ids = []
        person_count = 0
        
        for r in results:
            if r.boxes.id is not None:
                track_ids = r.boxes.id.int().cpu().tolist()
                classes = r.boxes.cls.int().cpu().tolist()
                boxes = r.boxes.xyxy.int().cpu().tolist()

                for track_id, cls, box in zip(track_ids, classes, boxes):
                    if cls == 0:  
                        person_count += 1
                        x1, y1, x2, y2 = box
                        cx, cy = self._compute_ground_point(x1, y1, x2, y2)
                        centroids[track_id] = (cx, cy)
                        active_ids.append(track_id)

        # Update tracking states
        for track_id in active_ids:
            pos = centroids[track_id]
            dist_to_service = np.linalg.norm(np.array(pos) - np.array(self.service_point))
            
            in_roi = False
            if self.roi_polygon is not None:
                in_roi = cv2.pointPolygonTest(self.roi_polygon, pos, False) >= 0

            if track_id not in self.tracked_persons:
                if in_roi or dist_to_service < SERVICE_RADIUS * 2:
                    self.tracked_persons[track_id] = {
                        "entry_time": current_time,
                        "state": "WAITING",
                        "wait_start": current_time,
                        "serve_start": None,
                        "exit_time": None,
                        "history": [pos],
                        "velocity": 0.0,
                        "wait_accumulated": 0.0,
                        "dwell_accumulated": 0.0,
                        "dist_to_service": dist_to_service
                    }
                    self.total_entered += 1
                    self.arrival_history.append(current_time)
                    self._add_event("Join", f"Person {track_id} joined.")
            else:
                p = self.tracked_persons[track_id]
                p["history"].append(pos)
                if len(p["history"]) > VELOCITY_WINDOW:
                    p["history"].pop(0)
                
                # Calculate velocity
                if len(p["history"]) >= 2:
                    dist = np.linalg.norm(np.array(p["history"][-1]) - np.array(p["history"][0]))
                    dt = VELOCITY_WINDOW / 20.0 # Assuming ~20 FPS
                    p["velocity"] = dist / dt
                
                p["dist_to_service"] = dist_to_service
                
                # State Machine Transitions
                if p["state"] in ["WAITING", "MOVING"]:
                    p["wait_accumulated"] = current_time - p["wait_start"]
                    
                    if dist_to_service <= SERVICE_RADIUS:
                        p["state"] = "SERVING"
                        p["serve_start"] = current_time
                        self._add_event("Info", f"Person {track_id} reached service point.")
                    elif p["velocity"] < VELOCITY_THRESHOLD:
                        p["state"] = "WAITING"
                    else:
                        p["state"] = "MOVING"
                        
                elif p["state"] == "SERVING":
                    if dist_to_service > SERVICE_RADIUS * 1.5:
                        p["state"] = "EXITING"
                        p["exit_time"] = current_time
                        self.total_served += 1
                        self.service_history.append(current_time)
                        srv_time = current_time - p["serve_start"]
                        self._add_event("Served", f"Person {track_id} served in {int(srv_time)}s.")
                
                elif p["state"] == "LOST":
                    # Re-entered
                    if in_roi or dist_to_service < SERVICE_RADIUS * 2:
                        p["state"] = "RETURNED"
                        self._add_event("Warning", f"Person {track_id} returned.")
                
                p["dwell_accumulated"] = current_time - p["entry_time"]

        # Handle exits / lost
        active_tracked_ids = [tid for tid, p in self.tracked_persons.items() if p["exit_time"] is None and p["state"] != "LOST"]
        for track_id in active_tracked_ids:
            if track_id not in active_ids:
                self.missing_frames[track_id] = self.missing_frames.get(track_id, 0) + 1
                if self.missing_frames[track_id] > EXIT_GRACE_FRAMES:
                    p = self.tracked_persons[track_id]
                    if p["state"] in ["WAITING", "MOVING", "RETURNED"]:
                        p["state"] = "LOST"
                        p["exit_time"] = current_time
                        self.total_abandoned += 1
                        self._add_event("Alert", f"Person {track_id} abandoned the queue.")
                    del self.missing_frames[track_id]
            else:
                if track_id in self.missing_frames:
                    del self.missing_frames[track_id]

        # Calculate live queue metrics
        queue_ids = [tid for tid, p in self.tracked_persons.items() if p["state"] in ["WAITING", "MOVING", "RETURNED"]]
        serving_ids = [tid for tid, p in self.tracked_persons.items() if p["state"] == "SERVING"]
        
        queue_length = len(queue_ids)
        self.occupancy_history.append(queue_length)
        if len(self.occupancy_history) > 300:
            self.occupancy_history.pop(0)
            
        if queue_length > self.peak_occupancy:
            self.peak_occupancy = queue_length
            if self.peak_occupancy % 5 == 0 and self.peak_occupancy > 0:
                self._add_event("Warning", f"Peak capacity reached: {self.peak_occupancy}")

        # Rates & Theory
        arr_rate, srv_rate, utilization = self._update_rates(current_time)
        
        active_waits = [p["wait_accumulated"] for tid, p in self.tracked_persons.items() if p["state"] in ["WAITING", "MOVING"]]
        avg_wait = sum(active_waits)/len(active_waits) if active_waits else 0
        max_wait = max(active_waits) if active_waits else 0

        # Health Model
        health = 100.0
        if avg_wait > WAIT_TIME_SLA_SEC:
            health -= 0.5 * (avg_wait - WAIT_TIME_SLA_SEC)
        if queue_length > MAX_CAPACITY:
            health -= 2.0 * (queue_length - MAX_CAPACITY)
        if utilization > 1.2:
            health -= 15.0
        health -= 5.0 * self.total_abandoned
        
        # Stability penalty based on velocity variance
        if queue_ids:
            vels = [self.tracked_persons[tid]["velocity"] for tid in queue_ids]
            if np.var(vels) > 10.0:
                health -= 10.0 # High oscillation/restlessness
                
        health = max(0, min(100, int(health)))
        
        if health >= 90:
            health_class = "Excellent"
        elif health >= 75:
            health_class = "Good"
        elif health >= 50:
            health_class = "Moderate"
        elif health >= 25:
            health_class = "Poor"
        else:
            health_class = "Critical"

        # Formation and Spline
        q_centroids = {tid: centroids[tid] for tid in queue_ids if tid in centroids}
        formation, f_conf, queue_order, spline_points = self._analyze_formation(q_centroids)
        
        queue_table = []
        for tid in queue_ids:
            p = self.tracked_persons[tid]
            pos = queue_order.index(tid) + 1 if tid in queue_order else 0
            eta = pos * (60.0 / srv_rate) if srv_rate > 0 else 0
            
            queue_table.append({
                "id": tid,
                "position": pos,
                "wait": int(p["wait_accumulated"]),
                "dwell": int(p["dwell_accumulated"]),
                "state": p["state"],
                "speed": round(p["velocity"], 1),
                "eta": int(eta),
                "dist": int(p["dist_to_service"])
            })

        queue_table.sort(key=lambda x: x["position"] if x["position"] > 0 else 999)

        # Cleanup
        for tid in list(self.tracked_persons.keys()):
            p = self.tracked_persons[tid]
            if p["exit_time"] is not None and (current_time - p["exit_time"]) > PRUNE_AFTER_SEC:
                del self.tracked_persons[tid]

        return {
            "total_count": person_count,
            "queue_length": queue_length,
            "serving_count": len(serving_ids),
            "queue_ids": queue_ids,
            "serving_ids": serving_ids,
            "avg_wait": round(avg_wait, 1),
            "max_wait": round(max_wait, 1),
            "arrival_rate": round(arr_rate, 2),
            "service_rate": round(srv_rate, 2),
            "utilization": round(utilization, 2),
            "throughput": self.total_served,
            "abandoned": self.total_abandoned,
            "health_score": health,
            "health_class": health_class,
            "formation": formation,
            "formation_conf": round(f_conf, 2),
            "spline_points": spline_points,
            "queue_table": queue_table,
            "events": list(self.events),
            "centroids": centroids
        }

    def draw_roi(self, frame):
        if self.roi_polygon is not None:
            cv2.polylines(frame, [self.roi_polygon], isClosed=True, color=(100, 100, 100), thickness=1, lineType=cv2.LINE_AA)
        cv2.circle(frame, self.service_point, SERVICE_RADIUS, (255, 0, 0), 1, cv2.LINE_AA)
        cv2.putText(frame, "SERVICE", (self.service_point[0]-25, self.service_point[1]-5), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255,0,0), 1)
        return frame
