"""Incremental decoding for Edge's 24 kHz mono, 48 kbit/s MP3 stream."""
import threading
import time
from contextlib import closing

import miniaudio
import pygame


class EdgeAudioBuffer(miniaudio.StreamableSource):
    def __init__(self, active):
        self.active = active
        self.data = bytearray()
        self.position = 0
        self.finished = False
        self.ready = threading.Condition()

    def feed(self, data):
        with self.ready:
            self.data.extend(data)
            self.ready.notify()

    def finish(self):
        with self.ready:
            self.finished = True
            self.ready.notify()

    def seek(self, offset, origin):
        # The MP3 header probe rewinds before decoding the first frame.
        if origin == miniaudio.SeekOrigin.START and offset == 0:
            self.position = 0
            return True
        return False

    def read(self, num_bytes):
        # Prime with eight frames, then limit decoder read-ahead to one frame.
        count = min(num_bytes, 1152 if self.position == 0 else 144)
        end = self.position + count
        with self.ready:
            while len(self.data) < end and not self.finished and self.active():
                self.ready.wait(0.02)
            if not self.active():
                return b""
            chunk = bytes(self.data[self.position:end])
            self.position += len(chunk)
            return chunk

    def play(self, on_start):
        samples = miniaudio.stream_any(
            self, miniaudio.FileFormat.MP3, nchannels=1, sample_rate=24000,
            frames_to_read=576,
        )
        channel = pygame.mixer.Channel(0)
        started = False
        with closing(samples):
            block = bytearray()
            for frame in samples:
                if not self.active():
                    return
                block.extend(frame.tobytes())
                if len(block) >= 6 * 576 * 2:  # 144 ms of signed 16-bit PCM
                    self._queue(channel, block)
                    if not started and self.active():
                        on_start()
                        started = True
                    block.clear()
            if block and self.active():
                self._queue(channel, block)
                if not started and self.active():
                    on_start()
            elif not started and self.active():
                raise ValueError("Edge 未返回可播放的音频")
            while self.active() and channel.get_busy():
                time.sleep(0.01)

    def _queue(self, channel, block):
        sound = pygame.mixer.Sound(buffer=bytes(block))
        while self.active() and channel.get_queue() is not None:
            time.sleep(0.005)
        if self.active():
            channel.queue(sound)
