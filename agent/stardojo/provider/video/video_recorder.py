import threading
import os
import time

import numpy as np
import cv2
import mss
import platform as _platform
from stardojo.log import Logger
from stardojo.config import Config
from stardojo.provider import BaseProvider

config = Config()
logger = Logger()

_IS_MAC = _platform.system() == "Darwin"
if _IS_MAC:
    import Quartz as _Quartz
else:
    _Quartz = None

def _grab_window_bgr(window_id):
    """Capture a single window's own content by id via Quartz (macOS).

    Unlike a screen-region grab, this reads the window's backing store directly, so it
    works even when the window is occluded or in a background/fullscreen Space. Returns a
    contiguous BGR ndarray, or None if capture failed.
    """
    if _Quartz is None or window_id is None:
        return None
    img = _Quartz.CGWindowListCreateImage(
        _Quartz.CGRectNull,
        _Quartz.kCGWindowListOptionIncludingWindow,
        int(window_id),
        _Quartz.kCGWindowImageBoundsIgnoreFraming | _Quartz.kCGWindowImageNominalResolution)
    if img is None:
        return None
    w = _Quartz.CGImageGetWidth(img)
    h = _Quartz.CGImageGetHeight(img)
    bpr = _Quartz.CGImageGetBytesPerRow(img)
    provider = _Quartz.CGImageGetDataProvider(img)
    data = _Quartz.CGDataProviderCopyData(provider)
    buf = np.frombuffer(data, dtype=np.uint8)[:h * bpr].reshape(h, bpr // 4, 4)[:, :w, :]
    return np.ascontiguousarray(buf[:, :, :3])  # BGRA -> BGR

class VideoRecordProvider(BaseProvider):

    def __init__(self,
                 video_path: str = None,
                 ):

        super(VideoRecordProvider, self).__init__()

        if video_path is None:
            video_path = os.path.join(config.work_dir, 'video.mp4')

        self.fps = config.video_fps
        self.video_path = video_path
        self.screen_region = config.env_region
        self.window_id = config.env_window_id
        self.frame_size = (self.screen_region[2], self.screen_region[3])

        self.thread_flag = True
        self.capture_enabled = False   # only grab during action execution
        self._clip_path = None         # set by resume_capture; read by the capture thread

        self.thread = threading.Thread(
            target=self.capture_screen,
            name='Screen Capture'
        )
        self.thread.daemon = True

        self.video_splits_dir = os.path.join(os.path.dirname(self.video_path), 'video_splits')
        os.makedirs(self.video_splits_dir, exist_ok=True)

        self.pre_text = None
        self.nlp = None
        if config.ocr_enabled:
            import spacy
            self.nlp = spacy.load("en_core_web_lg")

        # self.video_ocr_extractor = VideoOCRExtractorProvider()

    def capture_screen(self):
        logger.write('Screen capture started')

        with mss.mss() as sct:
            region = self.screen_region
            region = {
                "left": region[0],
                "top": region[1],
                "width": region[2],
                "height": region[3],
            }

            use_window_capture = _IS_MAC and self.window_id is not None

            def grab_bgr():
                """Return a BGR frame: window-targeted on macOS, else screen-region via mss."""
                if use_window_capture:
                    win = _grab_window_bgr(self.window_id)
                    if win is not None:
                        return win
                # fallback (non-mac, missing id, or window capture failed)
                return cv2.cvtColor(np.array(sct.grab(region)), cv2.COLOR_BGRA2BGR)

            # Probe one grab to learn the TRUE pixel size; the writer must match the
            # captured frame size or OpenCV writes nothing.
            probe = grab_bgr()
            self.frame_size = (probe.shape[1], probe.shape[0])  # (width, height)

            # The capture thread exclusively owns the per-step writer. The main thread only
            # toggles capture_enabled and sets _clip_path (in resume_capture), so no lock is
            # needed: frames go straight to this step's clip file on disk, never to RAM.
            writer = None
            writer_path = None

            def close_writer():
                nonlocal writer, writer_path
                if writer is not None:
                    writer.release()
                    writer = None
                    writer_path = None

            while self.thread_flag:
                try:
                    if not self.capture_enabled:
                        close_writer()
                        time.sleep(0.02)
                        continue

                    frame = grab_bgr()

                    # The writer is locked to the probe's frame_size, but the captured size
                    # can change mid-run (e.g. the window is dragged to a monitor with a
                    # different size/DPI). Rescale to the fixed size so writes never fail.
                    if (frame.shape[1], frame.shape[0]) != self.frame_size:
                        frame = cv2.resize(frame, self.frame_size)

                    # Open (or switch to) this step's clip writer lazily, so a step that
                    # captures no frame never creates an empty file.
                    if writer is None or writer_path != self._clip_path:
                        close_writer()
                        writer_path = self._clip_path
                        writer = cv2.VideoWriter(
                            writer_path, cv2.VideoWriter_fourcc(*'avc1'), self.fps, self.frame_size)

                    writer.write(frame)

                    time.sleep(config.duplicate_frames / config.video_fps - 0.05) # 0.05: time for taking a screenshots

                except KeyboardInterrupt:
                    logger.write('Screen capture interrupted')
                    self.finish_capture()

            close_writer()


    def start_capture(self):
        self.thread.start()

    def pause_capture(self):
        self.capture_enabled = False

    def resume_capture(self, clip_path):
        self._clip_path = clip_path
        self.capture_enabled = True

    def finish_capture(self):
        if not self.thread.is_alive():
            logger.write('Screen capture thread is not executing')
        else:
            self.thread_flag = False  # Set the flag to False to signal the thread to stop
            self.thread.join()  # Now we wait for the thread to finish
            logger.write('Screen capture finished')
