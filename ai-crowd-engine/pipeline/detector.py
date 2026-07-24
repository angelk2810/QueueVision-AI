import cv2
from ultralytics import YOLO


class Detector:
    def __init__(self, model_path="yolov8n.pt", conf=0.25, imgsz=1280):
        self.model = YOLO(model_path)
        self.conf = conf
        self.imgsz = imgsz
        print(f"YOLO model {model_path} loaded. (conf={conf}, imgsz={imgsz})")

    def detect(self, frame):
        """
        Runs stateless object detection on the frame.
        Returns the raw results object.
        """
        results = self.model(frame, conf=self.conf, classes=[0],
                             imgsz=self.imgsz, verbose=False)
        return results

    def track(self, frame, persist=True):
        """
        Runs stateful object tracking using custom ByteTrack config.
        Returns the tracked results.
        """
        results = self.model.track(frame, persist=persist,
                                   tracker="bytetrack_override.yaml",
                                   classes=[0], conf=self.conf,
                                   imgsz=self.imgsz, verbose=False)
        return results
