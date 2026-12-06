"""Size limits for the cloud adapter's ok-script binary frame stream."""

from ok.device.capture_methods.browser_webrtc import HEADER_SIZE, WebRtcFrameReceiver, unmask

# A 3840x2160 BGRA source with 4 KiB-aligned rows (also covers I420/NV12).
# The route viewport stays at 1920x1080 regardless of the source resolution.
MAX_FRAME_BYTES = HEADER_SIZE + 16_384 * 2160


class CloudFrameReceiver(WebRtcFrameReceiver):
    def _read_message(self, sock):
        # The pinned receiver has no hook before it grows its reusable message buffer.
        header = memoryview(bytearray(8))
        total = 0
        while True:
            self._read_exact(sock, header[:2])
            first, second = header[:2]
            length = second & 0x7f
            if length >= 126:
                extended = header[:2 if length == 126 else 8]
                self._read_exact(sock, extended)
                length = int.from_bytes(extended, "big")
            opcode = first & 0x0f
            if opcode == 8:
                raise ConnectionError("WebRTC tap closed")
            control = opcode in (9, 10)
            if control and (length > 125 or not first & 0x80):
                raise ConnectionError("Invalid WebRTC control frame")
            if not control and length > MAX_FRAME_BYTES - total:
                raise ConnectionError("WebRTC frame exceeds the cloud capture limit")
            mask = header[:4] if second & 0x80 else None
            if mask is not None:
                self._read_exact(sock, mask)
            if control:
                self._read_exact(sock, memoryview(bytearray(length)))
                continue
            end = total + length
            if end > len(self.buf):
                self.buf.extend(bytearray(end - len(self.buf)))
            self._read_exact(sock, memoryview(self.buf)[total:end])
            if mask is not None:
                unmask(self.buf, total, length, mask)
            total = end
            if first & 0x80:
                return memoryview(self.buf)[:total]
