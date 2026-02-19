import atexit
import glob
import json
import os
import threading
import time
import uuid
from typing import Dict, Any, Tuple, List
from urllib.parse import urlparse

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
HIDDEN_DEVICE_INDICES = {1, 3}

CONFIG_LOCK = threading.Lock()
CONFIG: Dict[str, Any] = DEFAULTS.copy()
DERIVED: Dict[str, Any] = {
    "gamma_lut": None,
    "gamma_last": None,
}
SOURCES_LOCK = threading.Lock()
SOURCES_FILE = "sources.json"
SNAPSHOT_LOCK = threading.Lock()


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
        if index in HIDDEN_DEVICE_INDICES:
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


def load_saved_sources() -> List[Dict[str, Any]]:
    if not os.path.exists(SOURCES_FILE):
        return []
    try:
        with open(SOURCES_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    sources = data.get("sources", [])
    cleaned: List[Dict[str, Any]] = []
    for item in sources:
        source_id = str(item.get("id", "")).strip()
        name = str(item.get("name", "")).strip() or "Camara HTTP"
        url = str(item.get("url", "")).strip()
        if not source_id or not url:
            continue
        cleaned.append({"id": source_id, "name": name, "url": url, "type": "http"})
    return cleaned


def save_sources(sources: List[Dict[str, Any]]) -> None:
    payload = {"sources": sources}
    with open(SOURCES_FILE, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=True, indent=2)


def mask_url(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return url
    if parsed.username or parsed.password:
        user = parsed.username or ""
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        auth = f"{user}:***@" if user else "***@"
        netloc = f"{auth}{host}{port}"
    else:
        netloc = parsed.netloc
    return parsed._replace(netloc=netloc).geturl()


def build_sources() -> List[Dict[str, Any]]:
    sources: List[Dict[str, Any]] = []
    for device in list_video_devices():
        name = device["name"] or f"Video {device['index']}"
        sources.append(
            {
                "id": f"local:{device['index']}",
                "type": "local",
                "name": name,
                "detail": device["path"],
                "value": device["index"],
            }
        )
    for item in load_saved_sources():
        sources.append(
            {
                "id": item["id"],
                "type": "http",
                "name": item["name"],
                "detail": mask_url(item["url"]),
                "value": item["url"],
            }
        )
    return sources


def get_source_label(source_id: str) -> str:
    for source in build_sources():
        if source["id"] == source_id:
            return source["name"]
    return source_id


def resolve_source(source_id: str) -> Tuple[str, Any] | None:
    if source_id.startswith("local:"):
        try:
            index = int(source_id.split(":", 1)[1])
        except (IndexError, ValueError):
            return None
        return ("local", index)
    if source_id.startswith("net:"):
        sources = load_saved_sources()
        match = next((item for item in sources if item.get("id") == source_id), None)
        if not match:
            return None
        return ("http", match["url"])
    return None


class CameraManager:
    def __init__(self, index: int = 0) -> None:
        self.source_type = "local"
        self.source_value = index
        self.source_id = f"local:{index}"
        self.cap = None
        self.frame_lock = threading.Lock()
        self.cap_lock = threading.Lock()
        self.frame = None
        self.running = False
        self.last_error = None
        self.fail_count = 0
        self.open()

    def open(self) -> None:
        with self.cap_lock:
            if self.cap is not None:
                self.cap.release()
            self.cap = None
            self.frame = None
        if self.source_type == "local":
            cap = cv2.VideoCapture(int(self.source_value), cv2.CAP_V4L2)
            if not cap.isOpened():
                cap = cv2.VideoCapture(int(self.source_value))
        else:
            cap = cv2.VideoCapture(str(self.source_value), cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap = cv2.VideoCapture(str(self.source_value))
        with self.cap_lock:
            self.cap = cap
            if not cap.isOpened():
                if self.source_type == "local":
                    self.last_error = f"No se pudo abrir /dev/video{self.source_value}"
                else:
                    self.last_error = "No se pudo abrir la fuente HTTP"
            else:
                self.last_error = None
                self.fail_count = 0
        if cap.isOpened() and self.source_type == "local":
            self.apply_camera_settings(CONFIG)

    def set_source(self, source_type: str, source_value: Any, source_id: str) -> None:
        if source_id == self.source_id:
            return
        self.source_type = source_type
        self.source_value = source_value
        self.source_id = source_id
        self.open()

    def set_index(self, index: int) -> None:
        if index == self.index:
            return
        self.index = index
        self.open()

    def apply_camera_settings(self, config: Dict[str, Any]) -> None:
        if self.cap is None or self.source_type != "local":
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
        with self.cap_lock:
            if self.cap is not None:
                self.cap.release()
            self.cap = None

    def _capture_loop(self) -> None:
        while self.running:
            with self.cap_lock:
                cap = self.cap
            if cap is None:
                time.sleep(0.05)
                continue
            with self.cap_lock:
                if self.cap is None:
                    time.sleep(0.02)
                    continue
                ok, frame = self.cap.read()
            if not ok:
                self.fail_count += 1
                if self.fail_count > 60:
                    self.open()
                    self.fail_count = 0
                    time.sleep(0.1)
                    continue
                time.sleep(0.02)
                continue
            self.fail_count = 0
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


def build_placeholder(text: str) -> np.ndarray:
    placeholder = np.zeros((360, 640, 3), dtype=np.uint8)
    cv2.putText(
        placeholder,
        text,
        (20, 60),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.1,
        (180, 180, 180),
        2,
        cv2.LINE_AA,
    )
    return placeholder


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
def mosaic() -> str:
    return render_template(
        "mosaic.html",
        sources=build_sources(),
    )


@app.route("/viewer")
def viewer() -> str:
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


@app.route("/snapshot")
def snapshot() -> Response:
    source_id = request.args.get("source_id", "").strip()
    resolved = resolve_source(source_id)
    if not resolved:
        return Response(status=404)
    source_type, source_value = resolved
    if source_id == camera.source_id:
        frame = camera.get_frame()
        if frame is None:
            frame = build_placeholder("Sin senal")
        ok, buffer = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
        if not ok:
            return Response(status=500)
        return Response(buffer.tobytes(), mimetype="image/jpeg")

    with SNAPSHOT_LOCK:
        if source_type == "local":
            cap = cv2.VideoCapture(int(source_value), cv2.CAP_V4L2)
            if not cap.isOpened():
                cap = cv2.VideoCapture(int(source_value))
        else:
            cap = cv2.VideoCapture(str(source_value), cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap = cv2.VideoCapture(str(source_value))

        frame = None
        try:
            for _ in range(3):
                ok, grabbed = cap.read()
                if ok and grabbed is not None:
                    frame = grabbed
                    break
                time.sleep(0.02)
        finally:
            cap.release()

    if frame is None:
        frame = build_placeholder("Sin senal")

    ok, buffer = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
    if not ok:
        return Response(status=500)
    return Response(buffer.tobytes(), mimetype="image/jpeg")


@app.route("/status")
def status() -> Response:
    ok = camera.cap is not None and camera.cap.isOpened()
    data = {
        "ok": ok,
        "source_id": camera.source_id,
        "source_type": camera.source_type,
        "source_label": get_source_label(camera.source_id),
    }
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
    return jsonify({"devices": list_video_devices(), "active": camera.source_id})


@app.route("/sources")
def sources() -> Response:
    return jsonify({"sources": build_sources(), "active": camera.source_id})


@app.route("/sources", methods=["POST"])
def add_source() -> Response:
    if not request.is_json:
        return jsonify({"ok": False, "error": "expected json"}), 400
    payload = request.get_json() or {}
    name = str(payload.get("name", "")).strip() or "Camara HTTP"
    url = str(payload.get("url", "")).strip()
    if not url.startswith("http://") and not url.startswith("https://"):
        return jsonify({"ok": False, "error": "invalid url"}), 400
    source_id = f"net:{uuid.uuid4().hex[:8]}"
    with SOURCES_LOCK:
        sources = load_saved_sources()
        sources.append({"id": source_id, "name": name, "url": url, "type": "http"})
        save_sources(sources)
    return jsonify({"ok": True, "id": source_id})


@app.route("/sources/remove", methods=["POST"])
def remove_source() -> Response:
    if not request.is_json:
        return jsonify({"ok": False, "error": "expected json"}), 400
    payload = request.get_json() or {}
    source_id = str(payload.get("id", "")).strip()
    if not source_id.startswith("net:"):
        return jsonify({"ok": False, "error": "invalid id"}), 400
    with SOURCES_LOCK:
        sources = load_saved_sources()
        sources = [item for item in sources if item.get("id") != source_id]
        save_sources(sources)
    return jsonify({"ok": True})


@app.route("/select_source", methods=["POST"])
def select_source() -> Response:
    if not request.is_json:
        return jsonify({"ok": False, "error": "expected json"}), 400
    payload = request.get_json() or {}
    source_id = str(payload.get("id", "")).strip()
    if not source_id:
        return jsonify({"ok": False, "error": "invalid id"}), 400
    if source_id.startswith("local:"):
        try:
            index = int(source_id.split(":", 1)[1])
        except (IndexError, ValueError):
            return jsonify({"ok": False, "error": "invalid local id"}), 400
        camera.set_source("local", index, source_id)
        return jsonify({"ok": True, "id": source_id})

    if source_id.startswith("net:"):
        sources = load_saved_sources()
        match = next((item for item in sources if item.get("id") == source_id), None)
        if not match:
            return jsonify({"ok": False, "error": "not found"}), 404
        camera.set_source("http", match["url"], source_id)
        return jsonify({"ok": True, "id": source_id})

    return jsonify({"ok": False, "error": "invalid id"}), 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False, threaded=True)
