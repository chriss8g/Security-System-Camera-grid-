import atexit
import glob
import os
import threading
import time
from typing import Dict, Any, Tuple, List

import cv2
import numpy as np
from flask import Flask, Response, jsonify, render_template, request

app = Flask(__name__)

DEFAULTS: Dict[str, Any] = {
    "resolution": "1280x720",
    "fps": 30,
    "auto_exposure": True,
    "exposure": -6.0,
    "gain": 0.0,
    "auto_white_balance": True,
    "white_balance": 4500,
    "brightness": 0,
    "contrast": 1.0,
    "gamma": 1.0,
    "saturation": 1.0,
    "sharpness": 0.0,
    "denoise": 0.0,
    "clahe": 0.0,
    "jpeg_quality": 85,
}

RANGES: Dict[str, Tuple[float, float]] = {
    "fps": (5, 60),
    "exposure": (-13.0, -1.0),
    "gain": (0.0, 255.0),
    "white_balance": (2800.0, 6500.0),
    "brightness": (-100.0, 100.0),
    "contrast": (0.5, 2.5),
    "gamma": (0.4, 2.5),
    "saturation": (0.0, 2.5),
    "sharpness": (0.0, 1.5),
    "denoise": (0.0, 1.0),
    "clahe": (0.0, 1.0),
    "jpeg_quality": (30, 95),
}

ALLOWED_RESOLUTIONS = [
    "640x480",
    "1280x720",
    "1920x1080",
    "2560x1440",
]

CONFIG_LOCK = threading.Lock()
CONFIG: Dict[str, Any] = DEFAULTS.copy()
DERIVED: Dict[str, Any] = {
    "gamma_lut": None,
    "gamma_last": None,
}


def clamp(value: float, min_val: float, max_val: float) -> float:
    return max(min_val, min(max_val, value))


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def coerce_value(key: str, value: Any) -> Any:
    default = DEFAULTS[key]
    if isinstance(default, bool):
        return parse_bool(value)
    if isinstance(default, int) and not isinstance(default, bool):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default
    if isinstance(default, float):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, str):
        return str(value)
    return value


def parse_resolution(resolution: str) -> Tuple[int, int]:
    try:
        width, height = resolution.lower().split("x")
        return int(width), int(height)
    except (ValueError, AttributeError):
        return 1280, 720


def build_gamma_lut(gamma: float) -> np.ndarray:
    gamma = max(0.1, float(gamma))
    inv = 1.0 / gamma
    table = np.array([
        ((i / 255.0) ** inv) * 255 for i in range(256)
    ]).astype("uint8")
    return table


DERIVED["gamma_lut"] = build_gamma_lut(CONFIG["gamma"])
DERIVED["gamma_last"] = CONFIG["gamma"]


def list_video_devices() -> List[Dict[str, Any]]:
    devices: List[Dict[str, Any]] = []
    for path in sorted(glob.glob("/dev/video*")):
        base = os.path.basename(path)
        if not base.startswith("video"):
            continue
        try:
            index = int(base.replace("video", ""))
        except ValueError:
            continue
        name_path = f"/sys/class/video4linux/{base}/name"
        name = ""
        if os.path.exists(name_path):
            try:
                with open(name_path, "r", encoding="utf-8") as handle:
                    name = handle.read().strip()
            except OSError:
                name = ""
        devices.append({"index": index, "path": path, "name": name})
    return devices


class CameraManager:
    def __init__(self, index: int = 0) -> None:
        self.index = index
        self.cap = None
        self.frame_lock = threading.Lock()
        self.cap_lock = threading.Lock()
        self.frame = None
        self.running = False
        self.last_error = None
        self.open()

    def open(self) -> None:
        if self.cap is not None:
            self.cap.release()
        cap = cv2.VideoCapture(self.index, cv2.CAP_V4L2)
        if not cap.isOpened():
            cap = cv2.VideoCapture(self.index)
        with self.cap_lock:
            self.cap = cap
            if not cap.isOpened():
                self.last_error = f"No se pudo abrir /dev/video{self.index}"
            else:
                self.last_error = None
        if cap.isOpened():
            self.apply_camera_settings(CONFIG)

    def set_index(self, index: int) -> None:
        if index == self.index:
            return
        self.index = index
        self.open()

    def apply_camera_settings(self, config: Dict[str, Any]) -> None:
        if self.cap is None:
            return
        with self.cap_lock:
            width, height = parse_resolution(config["resolution"])
            self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(width))
            self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(height))
            self.cap.set(cv2.CAP_PROP_FPS, float(config["fps"]))

            if config["auto_exposure"]:
                self.cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.75)
            else:
                self.cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0.25)
                self.cap.set(cv2.CAP_PROP_EXPOSURE, float(config["exposure"]))
                self.cap.set(cv2.CAP_PROP_GAIN, float(config["gain"]))

            if config["auto_white_balance"]:
                self.cap.set(cv2.CAP_PROP_AUTO_WB, 1)
            else:
                self.cap.set(cv2.CAP_PROP_AUTO_WB, 0)
                self.cap.set(cv2.CAP_PROP_WB_TEMPERATURE, float(config["white_balance"]))

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        thread = threading.Thread(target=self._capture_loop, daemon=True)
        thread.start()

    def stop(self) -> None:
        self.running = False
        if self.cap is not None:
            self.cap.release()

    def _capture_loop(self) -> None:
        while self.running:
            if self.cap is None:
                time.sleep(0.05)
                continue
            with self.cap_lock:
                ok, frame = self.cap.read()
            if not ok:
                time.sleep(0.02)
                continue
            with self.frame_lock:
                self.frame = frame
            time.sleep(0.001)

    def get_frame(self) -> np.ndarray | None:
        with self.frame_lock:
            if self.frame is None:
                return None
            return self.frame.copy()


camera = CameraManager(index=0)
camera.start()


@atexit.register
def _release_camera() -> None:
    camera.stop()


def apply_processing(frame: np.ndarray, config: Dict[str, Any]) -> np.ndarray:
    img = frame

    brightness = float(config["brightness"])
    contrast = float(config["contrast"])
    if brightness != 0 or contrast != 1.0:
        img = cv2.convertScaleAbs(img, alpha=contrast, beta=brightness)

    gamma = float(config["gamma"])
    if gamma != 1.0:
        if DERIVED["gamma_last"] != gamma:
            DERIVED["gamma_lut"] = build_gamma_lut(gamma)
            DERIVED["gamma_last"] = gamma
        img = cv2.LUT(img, DERIVED["gamma_lut"])

    saturation = float(config["saturation"])
    if saturation != 1.0:
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
        hsv[..., 1] *= saturation
        hsv[..., 1] = np.clip(hsv[..., 1], 0, 255)
        img = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    clahe_strength = float(config["clahe"])
    if clahe_strength > 0:
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        l_chan, a_chan, b_chan = cv2.split(lab)
        clip_limit = 2.0 + clahe_strength * 4.0
        clahe = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(8, 8))
        l_chan = clahe.apply(l_chan)
        lab = cv2.merge((l_chan, a_chan, b_chan))
        img = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)

    sharpness = float(config["sharpness"])
    if sharpness > 0:
        blur = cv2.GaussianBlur(img, (0, 0), 1.2)
        img = cv2.addWeighted(img, 1 + sharpness * 1.5, blur, -sharpness * 1.5, 0)

    denoise = float(config["denoise"])
    if denoise > 0:
        ksize = int(denoise * 4) * 2 + 1
        img = cv2.GaussianBlur(img, (ksize, ksize), 0)

    return img


def update_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    changed_camera = False
    with CONFIG_LOCK:
        for key, value in updates.items():
            if key not in CONFIG:
                continue
            if key == "resolution":
                if isinstance(value, str) and value in ALLOWED_RESOLUTIONS:
                    CONFIG[key] = value
                    changed_camera = True
                continue

            CONFIG[key] = coerce_value(key, value)

            if key in RANGES:
                min_val, max_val = RANGES[key]
                CONFIG[key] = clamp(float(CONFIG[key]), float(min_val), float(max_val))
                if isinstance(DEFAULTS[key], int) and not isinstance(DEFAULTS[key], bool):
                    CONFIG[key] = int(CONFIG[key])

            if key in {"fps", "auto_exposure", "exposure", "gain", "auto_white_balance", "white_balance"}:
                changed_camera = True

        if DERIVED["gamma_last"] != CONFIG["gamma"]:
            DERIVED["gamma_lut"] = build_gamma_lut(CONFIG["gamma"])
            DERIVED["gamma_last"] = CONFIG["gamma"]

    if changed_camera:
        camera.apply_camera_settings(CONFIG)

    return CONFIG.copy()


@app.route("/")
def index() -> str:
    return render_template(
        "index.html",
        defaults=DEFAULTS,
        resolutions=ALLOWED_RESOLUTIONS,
    )


@app.route("/config")
def get_config() -> Response:
    with CONFIG_LOCK:
        return jsonify(CONFIG)


@app.route("/settings", methods=["POST"])
def set_settings() -> Response:
    if not request.is_json:
        return jsonify({"ok": False, "error": "expected json"}), 400
    updates = request.get_json() or {}
    updated = update_config(updates)
    return jsonify({"ok": True, "config": updated})


@app.route("/reset", methods=["POST"])
def reset_settings() -> Response:
    with CONFIG_LOCK:
        CONFIG.clear()
        CONFIG.update(DEFAULTS)
        DERIVED["gamma_lut"] = build_gamma_lut(CONFIG["gamma"])
        DERIVED["gamma_last"] = CONFIG["gamma"]
    camera.apply_camera_settings(CONFIG)
    return jsonify({"ok": True, "config": CONFIG})


@app.route("/video_feed")
def video_feed() -> Response:
    def generate():
        while True:
            frame = camera.get_frame()
            if frame is None:
                time.sleep(0.05)
                continue
            with CONFIG_LOCK:
                config_copy = CONFIG.copy()
            processed = apply_processing(frame, config_copy)
            encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), int(config_copy["jpeg_quality"])]
            ok, buffer = cv2.imencode(".jpg", processed, encode_params)
            if not ok:
                continue
            jpg = buffer.tobytes()
            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
            )

    return Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/status")
def status() -> Response:
    ok = camera.cap is not None and camera.cap.isOpened()
    data = {"ok": ok, "index": camera.index}
    if ok:
        with camera.cap_lock:
            data.update(
                {
                    "width": int(camera.cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                    "height": int(camera.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                    "fps": int(camera.cap.get(cv2.CAP_PROP_FPS)),
                }
            )
    if camera.last_error:
        data["error"] = camera.last_error
    return jsonify(data)


@app.route("/devices")
def devices() -> Response:
    return jsonify({"devices": list_video_devices(), "active": camera.index})


@app.route("/select_camera", methods=["POST"])
def select_camera() -> Response:
    if not request.is_json:
        return jsonify({"ok": False, "error": "expected json"}), 400
    payload = request.get_json() or {}
    index = payload.get("index")
    try:
        index = int(index)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "invalid index"}), 400
    camera.set_index(index)
    return jsonify({"ok": True, "index": camera.index})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False, threaded=True)
