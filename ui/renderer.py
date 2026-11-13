import cv2

class Renderer:

    COLORS = {
        "person": (255, 80, 80),
        "backpack": (255, 170, 0),
        "handbag": (0, 170, 255),
        "suitcase": (170, 80, 255),
        "bottle": (0, 200, 120),
        "cup": (80, 180, 255),
        "laptop": (255, 120, 180),
        "cell phone": (180, 120, 40),
    }

    def draw(self, frame, detections, associations=None):
        frame_copy = frame.copy()

        for detection in detections:
            association = (associations or {}).get(detection.track_id) if detection.label.casefold() == "person" else None
            self._draw_box(frame_copy, detection, association)

        return frame_copy

    def _draw_box(self, image, detection, association=None):
        x1, y1, x2, y2 = map(int, detection.box)
        track = detection.track_id if detection.track_id is not None else "?"
        label = f"{detection.label} #{track} {detection.conf:.2f}"
        if association is not None:
            suffix = " ?" if association.status == "uncertain" else ""
            label = f"Pessoa {association.visit_id[-6:]}{suffix} {detection.conf:.2f}"

        color = self.COLORS.get(detection.label.casefold(), (0, 255, 0))
        cv2.rectangle(image, (x1, y1), (x2, y2), color, 2)
        (text_width, text_height), baseline = cv2.getTextSize(
            label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2
        )
        text_y = max(y1 - 6, text_height + baseline + 2)
        cv2.rectangle(image, (x1, text_y - text_height - baseline - 4), (x1 + text_width + 6, text_y + 2), color, -1)
        cv2.putText(image, label, (x1 + 3, text_y - 2),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
