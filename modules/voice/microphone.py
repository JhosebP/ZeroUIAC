import queue

import numpy as np
import sounddevice as sd


class MicrophoneStream:

    def __init__(
        self,
        sample_rate=16000,
        block_size=8000,
        gain=1.0
    ):

        self.sample_rate = sample_rate
        self.block_size = block_size
        self.gain = gain

        self.audio_queue = queue.Queue(maxsize=4)
        self.permitted = lambda: False

        self.stream = None

    def _callback(
        self,
        indata,
        frames,
        time,
        status
    ):

        if not self.permitted():
            return
        if status:
            print(
                f"Micrófono: {status}"
            )

        data = np.frombuffer(
            bytes(indata),
            dtype=np.int16
        ).astype(np.float32)

        data *= self.gain

        data = np.clip(
            data,
            -32768,
            32767
        ).astype(np.int16)

        if self.permitted():
            try:
                self.audio_queue.put_nowait(data.tobytes())
            except queue.Full:
                pass

    def start(self):

        if not self.permitted():
            raise PermissionError("Micrófono no autorizado")
        self.stream = sd.RawInputStream(
            samplerate=self.sample_rate,
            blocksize=self.block_size,
            dtype="int16",
            channels=1,
            callback=self._callback
        )

        if not self.permitted():
            raise PermissionError("Micrófono no autorizado")
        self.stream.start()

    def read(self, timeout=0.5):

        try:

            return self.audio_queue.get(
                timeout=timeout
            )

        except queue.Empty:

            return None

    def stop(self):
        self.permitted = lambda: False
        self.audio_queue = queue.Queue(maxsize=4)

        if self.stream is not None:

            stream, self.stream = self.stream, None
            try:
                stream.stop()
            except Exception as stop_error:
                try:
                    stream.close()
                except Exception as close_error:
                    raise RuntimeError(
                        f"Error de parada: {stop_error}. Error de cierre: {close_error}"
                    ) from stop_error
                raise
            stream.close()