import unittest

from app.__main__ import CameraConfig


class CameraConfigTest(unittest.TestCase):
    def test_separate_rtsp_port(self):
        camera = CameraConfig("front", "Front Door", "user:pass@192.0.2.1:8080,554")

        self.assertEqual(camera.rtsp_port, "554")
        self.assertEqual(camera.port, "8080")
        self.assertEqual(camera.url, "192.0.2.1:8080")

    def test_rtsp_port_defaults_to_camera_port(self):
        camera = CameraConfig("front", "Front Door", "user:pass@192.0.2.1:8080")

        self.assertEqual(camera.rtsp_port, "8080")
