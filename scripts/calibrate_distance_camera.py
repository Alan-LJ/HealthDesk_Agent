"""Fit D3 camera intrinsics from offline checkerboard photos and record a measured screen plane."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys

import numpy as np


MIN_VIEWS = 10


def screen_normal(pitch_down_deg, normal):
    """Unit vector from the screen toward the viewer in camera axes (right, down, forward)."""
    if normal is None:
        if not -90 < pitch_down_deg < 90:
            raise ValueError("Pitch must be strictly between -90 and 90 degrees")
        theta = math.radians(pitch_down_deg)
        return [0.0, -math.sin(theta), math.cos(theta)]
    length = math.hypot(*normal)
    if not math.isfinite(length) or normal[2] <= 0:
        raise ValueError("Expected a finite screen normal with positive Z toward the viewer")
    return [v / length for v in normal]


def read_views(cv2, directory, pattern):
    paths = sorted(p for p in directory.iterdir()
                   if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    size = None
    views = {}
    for path in paths:
        image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8),
                             cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
        if image is None:
            raise ValueError(f"{path.name}: unreadable image")
        if size is not None and size != image.shape[::-1]:
            raise ValueError(f"{path.name}: mixed resolutions, expected {size[0]}x{size[1]}")
        size = image.shape[::-1]
        if max(pattern) >= max(size):
            raise ValueError("Too many inner corners for this image size")
        found, points = cv2.findChessboardCornersSB(image, pattern)
        if not found:
            print(f"Skipping {path.name}: no complete checkerboard", file=sys.stderr)
            continue
        views[points.tobytes()] = points
    print(f"Usable distinct views: {len(views)}/{len(paths)}")
    if len(views) < MIN_VIEWS:
        raise ValueError(f"Need at least {MIN_VIEWS} distinct detected checkerboards")
    if not (320 <= size[0] <= 1920 and 240 <= size[1] <= 1080):
        print("Warning: outside Screen Guard UI resolution range. Prefer 640x480 or 1280x720.",
              file=sys.stderr)
    return size, list(views.values())


def fit_intrinsics(cv2, size, pattern, views):
    width, height = size
    cols, rows = pattern
    # Square size only scales the discarded board translations. It cannot locate the screen.
    grid = np.zeros((cols * rows, 3), dtype=np.float32)
    grid[:, :2] = np.mgrid[:cols, :rows].T.reshape(-1, 2)
    rms, matrix, coeffs, rotations, _ = cv2.calibrateCamera(
        [grid] * len(views), views, size, None, None
    )
    print(f"Resolution: {width}x{height}, reprojection RMS: {rms:.4f} px")
    fx, fy, cx, cy = map(float, (matrix[0, 0], matrix[1, 1], matrix[0, 2], matrix[1, 2]))
    if not (0 <= rms <= 2 and np.isfinite(matrix).all() and np.isfinite(coeffs).all()
            and fx > 0 and fy > 0 and 0 <= cx < width and 0 <= cy < height):
        raise ValueError("Unreliable intrinsics or RMS above 2 px. Check board flatness and image quality")

    # Merely translating a front-facing board can yield a small RMS with arbitrary focal lengths.
    axes = np.array([cv2.Rodrigues(r)[0][:, 2] for r in rotations])
    if (not np.isfinite(axes).all()
            or np.linalg.svd(axes, compute_uv=False)[-1] < .04 * math.sqrt(len(views))):
        raise ValueError("Insufficient pose diversity. Tilt the board left/right and up/down")
    return {"frame_width": width, "frame_height": height, "fx": fx, "fy": fy,
            "cx": cx, "cy": cy, "distortion": coeffs.ravel().tolist()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images", required=True, type=Path,
                        help="Directory with 10+ JPG/PNGs tilted around both axes at the exact capture "
                             "resolution (prefer 640x480 or 1280x720)")
    parser.add_argument("--cols", required=True, type=int, help="Inner corner columns")
    parser.add_argument("--rows", required=True, type=int, help="Inner corner rows")
    parser.add_argument("--camera-index", required=True, type=int, help="Capture device index to record")
    pose = parser.add_mutually_exclusive_group(required=True)
    pose.add_argument("--pitch-down-deg", type=float,
                      help="Measured optical axis pitch from screen normal, positive down, zero yaw and roll")
    pose.add_argument("--normal", type=float, nargs=3, metavar=("X", "Y", "Z"),
                      help="Measured viewer-facing screen normal in camera axes (right, down, forward)")
    parser.add_argument("--lens-offset-cm", type=float, required=True,
                        help="Measured perpendicular offset of optical center from screen, positive toward viewer")
    parser.add_argument("--output", required=True, type=Path, help="New camera JSON file")
    args = parser.parse_args(argv)
    try:
        import cv2
    except ImportError:
        parser.error("OpenCV required. Install the project's vision dependencies")
    try:
        if args.output.exists():
            raise FileExistsError(f"Refusing to overwrite {args.output}")
        if min(args.cols, args.rows) < 3 or args.camera_index < 0:
            raise ValueError("Need at least 3x3 inner corners and a nonnegative camera index")
        if not math.isfinite(args.lens_offset_cm):
            raise ValueError("Lens offset must be finite")
        normal = screen_normal(args.pitch_down_deg, args.normal)
        pattern = args.cols, args.rows
        size, views = read_views(cv2, args.images, pattern)
        data = {"camera_index": args.camera_index, **fit_intrinsics(cv2, size, pattern, views),
                "normal": normal, "lens_offset_cm": args.lens_offset_cm}
        payload = json.dumps(data, allow_nan=False, indent=2)
        with args.output.open("x", encoding="utf-8") as out:
            out.write(payload + "\n")
        print(f"Saved {args.output} with manually supplied screen geometry")
    except (OSError, ValueError, cv2.error, np.linalg.LinAlgError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
