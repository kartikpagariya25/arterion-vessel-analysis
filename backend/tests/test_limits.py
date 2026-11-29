"""Hostile or oversized media must be refused with a clear message, not crash the service or exhaust its memory."""
import io
import os
import struct
import tempfile
import zlib

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import common
from app.main import app

client = TestClient(app)


def _png_bomb(width, height):
    """A valid PNG a few hundred KB big that claims to be width x height pixels."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    z, row, out = zlib.compressobj(9), b"\x00" * (width + 1), bytearray()
    for _ in range(height):
        out += z.compress(row)
    out += z.flush()
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", bytes(out)) + chunk(b"IEND", b""))


def _avi(n_frames, w=64, h=64):
    path = os.path.join(tempfile.mkdtemp(), "v.avi")
    vw = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 25, (w, h))
    rng = np.random.default_rng(0)
    for _ in range(n_frames):
        vw.write(rng.integers(0, 255, (h, w, 3), dtype=np.uint8))
    vw.release()
    with open(path, "rb") as f:
        return f.read()


def _upload(data, name):
    return client.post("/uploads", files={"file": (name, io.BytesIO(data))}).json()["file_url"]


def test_a_decompression_bomb_image_is_refused_with_a_clear_message():
    r = client.post("/vessel-analysis/predict", json={"file_url": _upload(_png_bomb(12000, 12000), "bomb.png")})
    assert r.status_code == 422 and "image" in r.json()["detail"].lower()


@pytest.mark.parametrize("stride", [0, -3, 1000])
def test_the_frame_stride_must_be_a_sensible_number(stride):
    r = client.post("/vessel-analysis/predict-video", json={"file_url": _upload(_avi(5), "v.avi"), "frame_stride": stride})
    assert r.status_code == 422


def test_videos_with_too_many_frames_are_refused(monkeypatch):
    monkeypatch.setattr(common, "MAX_VIDEO_FRAMES", 5)
    r = client.post("/vessel-analysis/predict-video", json={"file_url": _upload(_avi(12), "v.avi")})
    assert r.status_code == 422 and "frames" in r.json()["detail"]


def test_videos_with_huge_frames_are_refused(monkeypatch):
    monkeypatch.setattr(common, "MAX_FRAME_PIXELS", 100)
    r = client.post("/vessel-analysis/predict-video", json={"file_url": _upload(_avi(5), "v.avi")})
    assert r.status_code == 422 and "larger" in r.json()["detail"]


def test_the_temporary_video_file_name_does_not_come_from_the_url(monkeypatch):
    from app.vessel_analysis import video_utils

    seen = []
    real = tempfile.mkstemp
    monkeypatch.setattr(video_utils.tempfile, "mkstemp", lambda suffix="", **kw: (seen.append(suffix), real(suffix=suffix, **kw))[1])
    url = _upload(_avi(3), "v.avi")
    client.post("/vessel-analysis/predict-video", json={"file_url": url + "?x=.exe;rm%20-rf"})
    assert seen and all(s in (".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v") for s in seen)
