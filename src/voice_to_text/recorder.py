"""Audio recording functionality."""

import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack
from typing import BinaryIO

from .config import CHANNELS, SAMPLE_RATE

logger = logging.getLogger(__name__)


class RecorderError(Exception):
    """Base exception for recorder errors."""


class ArecordNotFoundError(RecorderError):
    """Raised when arecord command is not available."""


class MicrophonePermissionError(RecorderError):
    """Raised when microphone permission is denied."""


class MicrophoneNotFoundError(RecorderError):
    """Raised when no microphone is found."""


def detect_audio_devices() -> list[str]:
    """Detect available audio recording devices using ALSA."""
    devices: list[str] = []

    if not shutil.which("arecord"):
        return devices

    try:
        result = subprocess.run(
            ["arecord", "-l"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if "card" in line and "device" in line:
                    parts = line.split(":")
                    if parts:
                        card_info = parts[0].strip()
                        card_num = (
                            card_info.split()[1] if len(card_info.split()) > 1 else None
                        )
                        if card_num:
                            devices.append(f"hw:{card_num},0")
    # Device discovery is best-effort, including subprocess output parsing.
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Error detecting audio devices: {e}")

    return devices


def find_working_microphone() -> str | None:
    """Find the first working microphone device."""
    devices = detect_audio_devices()

    for device in devices:
        try:
            result = subprocess.run(
                [
                    "arecord",
                    "-D",
                    device,
                    "-f",
                    "S16_LE",
                    "-r",
                    str(SAMPLE_RATE),
                    "-c",
                    str(CHANNELS),
                    "-d",
                    "1",
                    "/dev/null",
                ],
                check=False,
                capture_output=True,
                timeout=2,
            )
            if result.returncode == 0:
                return device
        # A probe failure must not prevent trying other devices.
        except Exception as e:  # noqa: BLE001
            logger.debug(f"Error testing device {device}: {e}")
            continue

    try:
        result = subprocess.run(
            [
                "arecord",
                "-D",
                "default",
                "-f",
                "S16_LE",
                "-r",
                str(SAMPLE_RATE),
                "-c",
                str(CHANNELS),
                "-d",
                "1",
                "/dev/null",
            ],
            check=False,
            capture_output=True,
            timeout=2,
        )
        if result.returncode == 0:
            return "default"
    # A failed default probe reports that no working microphone was found.
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Error testing default device: {e}")

    return None


class Recorder:
    def __init__(self, device: str | None = None):
        if device is None:
            device = find_working_microphone() or "default"
        self.device = device
        self._interrupted = False
        self._process: subprocess.Popen | None = None
        self._audio_path: str | None = None
        self._level_monitor_thread: threading.Thread | None = None
        self._current_level: float = 0.0
        self._monitoring: bool = False
        self._draining_audio: bool = False
        self._audio_file_handle: BinaryIO | None = None
        self._audio_file_stack: ExitStack | None = None
        self._finalization_succeeded: bool | None = None
        self._reader_succeeded: bool = True
        self._discard_after_reader: bool = False

    def check_arecord_available(self) -> bool:
        """Check if arecord command is available."""
        return shutil.which("arecord") is not None

    def check_microphone(self) -> tuple[bool, float | None]:
        """Check if microphone is available and return (success, level)."""
        if not self.check_arecord_available():
            return False, None

        try:
            result = subprocess.run(
                [
                    "arecord",
                    "-D",
                    self.device,
                    "-f",
                    "S16_LE",
                    "-r",
                    str(SAMPLE_RATE),
                    "-c",
                    str(CHANNELS),
                    "-d",
                    "1",
                    "/dev/null",
                ],
                check=False,
                capture_output=True,
                timeout=2,
            )
            if result.returncode == 0:
                return True, 0.5
            elif result.returncode == 13 or result.returncode == 1:
                return False, None
        except subprocess.TimeoutExpired:
            return True, 0.5
        except FileNotFoundError:
            return False, None
        except PermissionError:
            return False, None
        # Any unexpected probe failure is reported as an unavailable microphone.
        except Exception as e:  # noqa: BLE001
            logger.debug(f"Error checking microphone: {e}")
        return False, None

    def validate_prerecording(self, test_duration: int = 2) -> tuple[bool, str]:
        """Validate microphone works before starting a long recording.

        Args:
            test_duration: Duration in seconds to test the microphone (default 2s)

        Returns:
            Tuple of (success, message)
        """
        if not self.check_arecord_available():
            return False, "arecord not found"

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            test_file = f.name

        try:
            proc = subprocess.Popen(
                [
                    "arecord",
                    "-D",
                    self.device,
                    "-f",
                    "S16_LE",
                    "-r",
                    str(SAMPLE_RATE),
                    "-c",
                    str(CHANNELS),
                    "-d",
                    str(test_duration),
                    test_file,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )

            _, stderr = proc.communicate(timeout=test_duration + 2)

            if proc.returncode != 0:
                if b"Permission denied" in stderr or proc.returncode == 13:
                    return False, "Permission denied"
                if b"no such device" in stderr or b"not found" in stderr:
                    return False, "Device not found"
                return False, f"Recording failed (code {proc.returncode})"

            if not os.path.exists(test_file):
                return False, "Audio file not created"

            file_size = os.path.getsize(test_file)
            if file_size < 1000:
                return (
                    False,
                    "No audio detected - microphone may be muted or disconnected",
                )

            expected_size = SAMPLE_RATE * CHANNELS * 2 * test_duration
            if file_size < expected_size * 0.5:
                return False, "Audio too quiet or device not working properly"

            return True, "Microphone validated successfully"

        except subprocess.TimeoutExpired:
            return False, "Recording test timed out"
        except PermissionError:
            return False, "Permission denied"
        # Keep unexpected validation failures in the (success, message) result.
        except Exception as e:  # noqa: BLE001
            return False, f"Validation error: {e}"
        finally:
            try:
                os.unlink(test_file)
            # Temporary-file cleanup must not replace the validation result.
            except Exception as e:  # noqa: BLE001
                logger.debug(f"Error cleaning up test file: {e}")

    def start_recording(self) -> str | None:
        """Start recording and return audio path."""
        if not self.check_arecord_available():
            raise ArecordNotFoundError(
                "arecord not found. Please install ALSA utilities (sudo apt install alsa-utils)"
            )

        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                audio_path = f.name
        except OSError as e:
            raise RecorderError(f"Failed to create temporary audio file: {e}") from e

        try:
            if self._level_monitor_thread and self._level_monitor_thread.is_alive():
                raise RecorderError("Previous recording is still shutting down")
            self._level_monitor_thread = None
            self._process = subprocess.Popen(
                [
                    "arecord",
                    "-D",
                    self.device,
                    "-f",
                    "S16_LE",
                    "-r",
                    str(SAMPLE_RATE),
                    "-c",
                    str(CHANNELS),
                    "-t",
                    "raw",
                    "-",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self._audio_path = audio_path
            # The audio reader/stop path owns the WAV file after startup.
            with ExitStack() as stack:
                self._audio_file_handle = stack.enter_context(open(audio_path, "wb"))
                self._audio_file_stack = stack.pop_all()

            self._write_wav_header(self._audio_file_handle)

            self._monitoring = True
            self._draining_audio = False
            self._finalization_succeeded = None
            self._reader_succeeded = True
            self._discard_after_reader = False
            self._current_level = 0.0
            self._level_monitor_thread = threading.Thread(
                target=self._read_audio_stream,
                daemon=True,
            )
            self._level_monitor_thread.start()

            return audio_path
        except PermissionError as e:
            self._discard_recording(audio_path)
            raise MicrophonePermissionError(
                f"Permission denied to access microphone: {e}"
            ) from e
        except FileNotFoundError as e:
            self._discard_recording(audio_path)
            raise MicrophoneNotFoundError(
                f"Recording device '{self.device}' not found. Check your audio devices."
            ) from e
        except OSError as e:
            self._discard_recording(audio_path)
            if "Permission denied" in str(e):
                raise MicrophonePermissionError(
                    f"Permission denied to access microphone: {e}"
                ) from e
            raise RecorderError(f"Failed to start recording: {e}") from e
        except Exception as e:
            self._discard_recording(audio_path)
            raise RecorderError(f"Failed to start recording: {e}") from e

    def _write_wav_header(self, f):
        """Write WAV header (will be updated with correct size on stop)."""
        import struct

        f.write(b"RIFF")
        f.write(struct.pack("<I", 0))
        f.write(b"WAVE")
        f.write(b"fmt ")
        f.write(struct.pack("<I", 16))
        f.write(struct.pack("<H", 1))
        f.write(struct.pack("<H", CHANNELS))
        f.write(struct.pack("<I", SAMPLE_RATE))
        f.write(struct.pack("<I", SAMPLE_RATE * CHANNELS * 2))
        f.write(struct.pack("<H", CHANNELS * 2))
        f.write(struct.pack("<H", 16))
        f.write(b"data")
        f.write(struct.pack("<I", 0))

    def _update_wav_header(self, f, data_size: int):
        """Update WAV header with correct sizes."""
        import struct

        f.seek(4)
        f.write(struct.pack("<I", 36 + data_size))
        f.seek(40)
        f.write(struct.pack("<I", data_size))

    def _read_audio_stream(self) -> None:
        """Read audio from arecord stdout, write to file, calculate levels."""
        import struct

        process = self._process
        try:
            if not process or not self._audio_file_handle:
                return

            if not process.stdout:
                return

            chunk_size = 3200
            stdout = process.stdout

            while self._monitoring or self._draining_audio:
                data = stdout.read(chunk_size)
                if not isinstance(data, bytes) or not data:
                    break

                if not self._audio_file_handle:
                    break
                self._audio_file_handle.write(data)

                if len(data) >= 2:
                    samples = struct.unpack(
                        f"<{len(data) // 2}h", data[: len(data) // 2 * 2]
                    )
                    if samples:
                        max_sample = max(abs(s) for s in samples)
                        self._current_level = min(1.0, max_sample / 32768.0)
        # Mark any reader failure so partial audio cannot be transcribed.
        except Exception as e:  # noqa: BLE001
            logger.debug(f"Error reading audio stream: {e}")
            self._reader_succeeded = False
        finally:
            self._finalization_succeeded = (
                self._reader_succeeded and self._finalize_audio_file()
            )
            if self._discard_after_reader:
                self._remove_audio_file()
            if process and process.stdout:
                try:
                    process.stdout.close()
                except OSError as e:
                    logger.debug("Failed to close arecord output: %s", e)
            if self._process is process:
                self._process = None

    def _finalize_audio_file(self) -> bool:
        """Update and close the WAV file after its reader has stopped."""
        audio_file = self._audio_file_handle
        self._audio_file_handle = None
        audio_file_stack = self._audio_file_stack
        self._audio_file_stack = None
        if not audio_file:
            return True

        success = True
        try:
            data_size = max(0, audio_file.tell() - 44)
            self._update_wav_header(audio_file, data_size)
        except OSError as e:
            logger.warning("Failed to finalize recording: %s", e)
            success = False
        finally:
            try:
                if audio_file_stack is None:
                    audio_file.close()
                else:
                    audio_file_stack.close()
            except OSError as e:
                logger.warning("Failed to close recording file: %s", e)
                success = False

        return success

    def _remove_audio_file(self) -> None:
        """Remove a recording that cannot be safely transcribed."""
        audio_path = self._audio_path
        self._audio_path = None
        if not audio_path:
            return

        try:
            os.unlink(audio_path)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning("Failed to remove recording %s: %s", audio_path, e)

    def _stop_level_monitoring(self) -> bool:
        """Wait briefly for the audio reader to finish draining the pipe."""
        thread = self._level_monitor_thread
        if not thread:
            return True

        try:
            thread.join(timeout=1)
        except RuntimeError:
            # Thread construction succeeded but start() failed.
            self._level_monitor_thread = None
            return True

        if thread.is_alive():
            logger.warning("Audio reader did not stop within one second")
            return False

        self._level_monitor_thread = None
        return True

    def _stop_process(self) -> subprocess.Popen | None:
        """Stop arecord without allowing a stuck process to block shutdown."""
        process = self._process

        if not process:
            return None

        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    logger.warning("arecord did not terminate; killing it")
                    process.kill()
                    process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired) as e:
            logger.warning("Failed to stop arecord: %s", e)

        return process

    def _discard_recording(self, audio_path: str) -> None:
        """Stop a failed recording attempt and remove its partial file."""
        try:
            if not self.stop_recording():
                return
        # If stopping raises, still attempt to discard partial audio.
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to stop partial recording %s: %s", audio_path, e)
        if self._audio_path == audio_path:
            self._remove_audio_file()
            return

        try:
            os.unlink(audio_path)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning("Failed to remove recording %s: %s", audio_path, e)

    def stop_recording(self) -> bool:
        """Stop recording and finalize WAV file."""
        self._draining_audio = True
        self._monitoring = False
        process = self._stop_process()
        reader_stopped = self._stop_level_monitoring()

        if not reader_stopped:
            self._discard_after_reader = True
            return False

        self._draining_audio = False

        if self._finalization_succeeded is None:
            self._finalization_succeeded = self._finalize_audio_file()
            if process and process.stdout:
                try:
                    process.stdout.close()
                except OSError as e:
                    logger.debug("Failed to close arecord output: %s", e)
            self._process = None

        if not self._finalization_succeeded:
            self._remove_audio_file()
            return False

        self._audio_path = None
        return True

    def record(
        self, duration: int, progress_callback=None, validate_mic: bool = True
    ) -> str | None:
        """Record audio for specified duration with optional progress callback.

        Args:
            duration: Recording duration in seconds (max 300)
            progress_callback: Optional callback(current, total)
            validate_mic: If True, run pre-recording mic validation for longer recordings

        Returns:
            Path to recorded audio file, or None if failed
        """
        from .config import MAX_DURATION

        self._interrupted = False

        duration = min(duration, MAX_DURATION)

        if duration > 10 and validate_mic:
            valid, _message = self.validate_prerecording(test_duration=2)
            if not valid:
                return None

        mic_available, _ = self.check_microphone()
        if not mic_available:
            return None

        try:
            audio_path = self.start_recording()
        except RecorderError:
            return None

        if not audio_path:
            return None

        try:
            for i in range(duration):
                if self._interrupted:
                    self.stop_recording()
                    return None

                if progress_callback:
                    progress_callback(i + 1, duration)
                else:
                    print(f"\rRecording: {duration - i}s remaining", end="", flush=True)

                time.sleep(1)

            if not progress_callback:
                print()

            if not self.stop_recording():
                return None

            if os.path.getsize(audio_path) < 1000:
                return None

            return audio_path

        # Stop and report failure even if an injected progress callback raises.
        except Exception as e:  # noqa: BLE001
            logger.debug(f"Error during recording: {e}")
            self.stop_recording()
            return None

    def interrupt(self):
        """Interrupt current recording."""
        self._interrupted = True
        self.stop_recording()

    def get_audio_level(self) -> float:
        """Get current audio input level (0.0 to 1.0)."""
        return self._current_level
