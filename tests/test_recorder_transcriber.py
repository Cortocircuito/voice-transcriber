"""Tests for voice_to_text package."""

import io
import subprocess
import threading
import time
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest

from voice_to_text.config import Config
from voice_to_text.recorder import (
    ArecordNotFoundError,
    MicrophoneNotFoundError,
    MicrophonePermissionError,
    Recorder,
    RecorderError,
)
from voice_to_text.transcriber import (
    ModelDownloadError,
    ModelLoadError,
    Transcriber,
    TranscriberError,
)


class TestConfig:
    def test_default_values(self):
        config = Config()
        assert config.duration == 15
        assert config.language == "en"
        assert config.ui_language == "en"
        assert config.recording_device is None
        assert config.model_size == "base"

    def test_validate_duration_valid(self):
        config = Config()
        assert config.validate_duration("30") == 30
        assert config.validate_duration("1") == 1
        assert config.validate_duration("300") == 300

    def test_validate_duration_invalid(self):
        config = Config()
        assert config.validate_duration("0") == 15
        assert config.validate_duration("-1") == 15
        assert config.validate_duration("301") == 15
        assert config.validate_duration("abc") == 15

    def test_get_language_label(self):
        config = Config()
        config.language = "en"
        assert config.get_language_label() == "English"
        config.language = "es"
        assert config.get_language_label() == "Spanish"


class TestRecorder:
    @pytest.fixture(autouse=True)
    def _mock_arecord_available(self) -> Iterator[None]:
        # The recording subprocesses are mocked; do not require the real binary.
        with patch(
            "voice_to_text.recorder.shutil.which", return_value="/usr/bin/arecord"
        ):
            yield

    @patch("voice_to_text.recorder.find_working_microphone")
    def test_init_default_device(self, mock_find):
        mock_find.return_value = "default"
        recorder = Recorder()
        assert recorder.device == "default"
        assert recorder._interrupted is False

    def test_init_custom_device(self):
        recorder = Recorder(device="hw:0,0")
        assert recorder.device == "hw:0,0"

    @patch("voice_to_text.recorder.find_working_microphone")
    @patch("voice_to_text.recorder.subprocess.run")
    def test_check_microphone_success(self, mock_run, mock_find):
        mock_find.return_value = "default"
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_run.return_value = mock_result

        recorder = Recorder()
        success, level = recorder.check_microphone()

        assert success is True
        assert level == 0.5
        mock_run.assert_called_once()

    @patch("voice_to_text.recorder.find_working_microphone")
    @patch("voice_to_text.recorder.subprocess.run")
    def test_check_microphone_failure(self, mock_run, mock_find):
        mock_find.return_value = "default"
        mock_run.side_effect = Exception("Device not found")

        recorder = Recorder()
        success, level = recorder.check_microphone()

        assert success is False
        assert level is None
        mock_run.assert_called_once()

    @patch("voice_to_text.recorder.subprocess.Popen")
    def test_start_recording(self, mock_popen):
        mock_proc = MagicMock()
        mock_popen.return_value = mock_proc

        recorder = Recorder(device="default")
        result = recorder.start_recording()

        assert result is not None
        assert result.endswith(".wav")

    def test_interrupt(self):
        recorder = Recorder(device="default")
        recorder._interrupted = False
        recorder.interrupt()
        assert recorder._interrupted is True

    @patch("voice_to_text.recorder.subprocess.Popen")
    @patch("voice_to_text.recorder.os.path.getsize")
    @patch("voice_to_text.recorder.os.path.exists")
    @patch("voice_to_text.recorder.os.unlink")
    def test_validate_prerecording_success(
        self, mock_unlink, mock_exists, mock_getsize, mock_popen
    ):
        mock_exists.return_value = True
        mock_getsize.return_value = 64000

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.communicate.return_value = (b"", b"")
        mock_popen.return_value = mock_proc

        recorder = Recorder(device="default")
        success, message = recorder.validate_prerecording(test_duration=1)

        assert success is True

    @patch("voice_to_text.recorder.subprocess.Popen")
    @patch("voice_to_text.recorder.os.path.exists")
    @patch("voice_to_text.recorder.os.unlink")
    def test_validate_prerecording_file_too_small(
        self, mock_unlink, mock_exists, mock_popen
    ):
        mock_exists.return_value = True

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.communicate.return_value = (b"", b"")
        mock_popen.return_value = mock_proc

        with patch("voice_to_text.recorder.os.path.getsize", return_value=100):
            recorder = Recorder(device="default")
            success, message = recorder.validate_prerecording(test_duration=1)

            assert success is False
            assert "No audio detected" in message or "quiet" in message.lower()

    @patch("voice_to_text.recorder.subprocess.Popen")
    @patch("voice_to_text.recorder.os.path.exists")
    @patch("voice_to_text.recorder.os.unlink")
    def test_validate_prerecording_permission_denied(
        self, mock_unlink, mock_exists, mock_popen
    ):
        mock_exists.return_value = False

        mock_proc = MagicMock()
        mock_proc.returncode = 13
        mock_proc.communicate.return_value = (b"", b"Permission denied")
        mock_popen.return_value = mock_proc

        recorder = Recorder(device="default")
        success, message = recorder.validate_prerecording(test_duration=1)

        assert (success, message) == (False, "Permission denied")

    @patch("voice_to_text.recorder.find_working_microphone")
    @patch.object(Recorder, "validate_prerecording")
    @patch("voice_to_text.recorder.time.sleep")
    @patch("voice_to_text.recorder.os.path.getsize")
    @patch("voice_to_text.recorder.os")
    def test_record_with_validation_long_duration(
        self, mock_os, mock_getsize, mock_sleep, mock_validate, mock_find
    ):
        mock_find.return_value = "default"
        mock_validate.return_value = (True, "OK")
        mock_getsize.return_value = 64000
        mock_os.path.getsize.return_value = 64000
        mock_os.path.exists.return_value = True

        with patch("voice_to_text.recorder.subprocess.Popen") as mock_popen:
            mock_proc = MagicMock()
            mock_popen.return_value = mock_proc

            with patch("voice_to_text.recorder.subprocess.run") as mock_run:
                mock_result = MagicMock()
                mock_result.returncode = 0
                mock_run.return_value = mock_result

                recorder = Recorder()
                result = recorder.record(duration=15, validate_mic=False)

                assert result is not None

    @patch("voice_to_text.recorder.find_working_microphone")
    @patch("voice_to_text.recorder.time.sleep")
    @patch("voice_to_text.recorder.os.path.getsize")
    @patch("voice_to_text.recorder.os")
    def test_record_short_duration_skips_validation(
        self, mock_os, mock_getsize, mock_sleep, mock_find
    ):
        mock_find.return_value = "default"
        mock_getsize.return_value = 64000
        mock_os.path.getsize.return_value = 64000
        mock_os.path.exists.return_value = True

        with patch("voice_to_text.recorder.subprocess.Popen") as mock_popen:
            mock_proc = MagicMock()
            mock_popen.return_value = mock_proc

            with patch("voice_to_text.recorder.subprocess.run") as mock_run:
                mock_result = MagicMock()
                mock_result.returncode = 0
                mock_run.return_value = mock_result

                recorder = Recorder()
                result = recorder.record(duration=5, validate_mic=False)

                assert result is not None

    @patch("voice_to_text.recorder.find_working_microphone")
    @patch("voice_to_text.recorder.os.path.getsize")
    @patch("voice_to_text.recorder.os")
    def test_record_empty_file_returns_none(self, mock_os, mock_getsize, mock_find):
        mock_find.return_value = "default"
        mock_getsize.return_value = 0
        mock_os.path.getsize.return_value = 0
        mock_os.path.exists.return_value = True

        with patch("voice_to_text.recorder.subprocess.Popen") as mock_popen:
            mock_proc = MagicMock()
            mock_popen.return_value = mock_proc

            with patch("voice_to_text.recorder.subprocess.run") as mock_run:
                mock_result = MagicMock()
                mock_result.returncode = 0
                mock_run.return_value = mock_result

                recorder = Recorder()
                result = recorder.record(duration=1, validate_mic=False)

                assert result is None


class TestTranscriber:
    def test_init_default_params(self):
        transcriber = Transcriber()
        assert transcriber.model_size == "base"
        assert transcriber.device == "cpu"
        assert transcriber.compute_type == "int8"
        assert transcriber._model is None

    def test_init_custom_params(self):
        transcriber = Transcriber(
            model_size="small", device="cuda", compute_type="float16"
        )
        assert transcriber.model_size == "small"
        assert transcriber.device == "cuda"
        assert transcriber.compute_type == "float16"

    def test_injected_console_used_for_errors(self):
        """An injected console (not the module default) receives error output."""
        mock_console = MagicMock()
        transcriber = Transcriber(console=mock_console)
        config = Config(language="en")

        # Missing audio file takes the early error path.
        success, text = transcriber.transcribe_streaming("/nope/missing.wav", config)

        assert success is False
        mock_console.print.assert_called_once()

    @patch("voice_to_text.transcriber.WhisperModel")
    def test_model_lazy_loading(self, mock_whisper):
        mock_model = MagicMock()
        mock_whisper.return_value = mock_model

        transcriber = Transcriber()
        assert transcriber._model is None

        _ = transcriber.model

        mock_whisper.assert_called_once_with("base", device="cpu", compute_type="int8")

    @patch("voice_to_text.transcriber.WhisperModel")
    def test_set_model_size_discards_the_loaded_model(self, mock_whisper):
        """A changed model size is lazily loaded for the next transcription."""
        transcriber = Transcriber(model_size="base")
        _ = transcriber.model

        transcriber.set_model_size("small")

        assert transcriber._model is None
        _ = transcriber.model
        assert mock_whisper.call_args_list[1].args[0] == "small"

    @patch("voice_to_text.transcriber.WhisperModel")
    @patch("voice_to_text.transcriber.os.path.exists")
    @patch("voice_to_text.transcriber.os.path.getsize")
    @patch("voice_to_text.transcriber.os.unlink")
    def test_transcribe_success(
        self, mock_unlink, mock_getsize, mock_exists, mock_whisper
    ):
        mock_exists.return_value = True
        mock_getsize.return_value = 1000

        mock_model = MagicMock()
        mock_whisper.return_value = mock_model

        mock_segment = MagicMock()
        mock_segment.text = "Hello world"
        mock_model.transcribe.return_value = ([mock_segment], None)

        transcriber = Transcriber()
        config = Config(language="en")
        success, text = transcriber.transcribe("/tmp/test.wav", config)

        assert success is True
        assert text == "Hello world"
        mock_unlink.assert_called_once_with("/tmp/test.wav")

    @patch("voice_to_text.transcriber.WhisperModel")
    @patch("voice_to_text.transcriber.os.path.exists")
    @patch("voice_to_text.transcriber.os.path.getsize")
    @patch("voice_to_text.transcriber.os.unlink")
    def test_transcribe_empty_result(
        self, mock_unlink, mock_getsize, mock_exists, mock_whisper
    ):
        mock_exists.return_value = True
        mock_getsize.return_value = 1000

        mock_model = MagicMock()
        mock_whisper.return_value = mock_model

        mock_model.transcribe.return_value = ([], None)

        transcriber = Transcriber()
        config = Config(language="en")
        success, text = transcriber.transcribe("/tmp/test.wav", config)

        assert success is True
        assert text == ""

    @patch("voice_to_text.transcriber.WhisperModel")
    @patch("voice_to_text.transcriber.os.path.exists")
    @patch("voice_to_text.transcriber.os.path.getsize")
    @patch("voice_to_text.transcriber.os.unlink")
    def test_transcribe_exception(
        self, mock_unlink, mock_getsize, mock_exists, mock_whisper
    ):
        mock_exists.return_value = True
        mock_getsize.return_value = 1000

        mock_model = MagicMock()
        mock_whisper.return_value = mock_model

        mock_model.transcribe.side_effect = Exception("Model error")

        transcriber = Transcriber()
        config = Config(language="en")
        success, text = transcriber.transcribe("/tmp/test.wav", config)

        assert success is False
        assert text == ""

    @patch("voice_to_text.transcriber.WhisperModel")
    @patch("voice_to_text.transcriber.os.path.exists")
    @patch("voice_to_text.transcriber.os.path.getsize")
    @patch("voice_to_text.transcriber.os.unlink")
    def test_transcribe_cleans_up_audio_file(
        self, mock_unlink, mock_getsize, mock_exists, mock_whisper
    ):
        mock_exists.return_value = True
        mock_getsize.return_value = 1000

        mock_model = MagicMock()
        mock_whisper.return_value = mock_model

        mock_segment = MagicMock()
        mock_segment.text = "Test"
        mock_model.transcribe.return_value = ([mock_segment], None)

        transcriber = Transcriber()
        config = Config()
        transcriber.transcribe("/tmp/audio.wav", config)

        mock_unlink.assert_called_once_with("/tmp/audio.wav")


class TestRecorderErrorHandling:
    def test_recorder_error_exception(self):
        with pytest.raises(RecorderError):
            raise RecorderError("Test error")

    def test_arecord_not_found_error(self):
        with pytest.raises(ArecordNotFoundError):
            raise ArecordNotFoundError("arecord not found")

    def test_microphone_not_found_error(self):
        with pytest.raises(MicrophoneNotFoundError):
            raise MicrophoneNotFoundError("No microphone found")

    def test_microphone_permission_error(self):
        with pytest.raises(MicrophonePermissionError):
            raise MicrophonePermissionError("Permission denied")

    @patch("voice_to_text.recorder.shutil.which")
    def test_check_arecord_available_true(self, mock_which):
        mock_which.return_value = "/usr/bin/arecord"
        recorder = Recorder(device="default")
        assert recorder.check_arecord_available() is True

    @patch("voice_to_text.recorder.shutil.which")
    def test_check_arecord_available_false(self, mock_which):
        mock_which.return_value = None
        recorder = Recorder(device="default")
        assert recorder.check_arecord_available() is False

    @patch("voice_to_text.recorder.subprocess.Popen")
    @patch("voice_to_text.recorder.shutil.which")
    def test_start_recording_arecord_not_found(self, mock_which, mock_popen):
        mock_which.return_value = None
        recorder = Recorder(device="default")
        with pytest.raises(ArecordNotFoundError, match="arecord not found"):
            recorder.start_recording()
        mock_popen.assert_not_called()

    @patch("voice_to_text.recorder.subprocess.Popen")
    @patch("voice_to_text.recorder.shutil.which")
    def test_start_recording_device_not_found(self, mock_which, mock_popen):
        mock_which.return_value = "/usr/bin/arecord"
        mock_popen.side_effect = FileNotFoundError("Device not found")
        recorder = Recorder(device="default")
        with pytest.raises(MicrophoneNotFoundError):
            recorder.start_recording()

    @patch("voice_to_text.recorder.subprocess.Popen")
    @patch("voice_to_text.recorder.shutil.which")
    def test_start_recording_permission_denied(self, mock_which, mock_popen):
        mock_which.return_value = "/usr/bin/arecord"
        mock_popen.side_effect = PermissionError("Permission denied")
        recorder = Recorder(device="default")
        with pytest.raises(MicrophonePermissionError):
            recorder.start_recording()

    @patch("voice_to_text.recorder.os.unlink")
    @patch("voice_to_text.recorder.subprocess.Popen")
    @patch("voice_to_text.recorder.tempfile.NamedTemporaryFile")
    @patch("voice_to_text.recorder.shutil.which")
    def test_start_recording_cleans_up_partial_file_on_failure(
        self, mock_which, mock_temp_file, mock_popen, mock_unlink
    ):
        """Startup failures remove the temporary WAV file they create."""
        mock_which.return_value = "/usr/bin/arecord"
        mock_popen.side_effect = FileNotFoundError("Device not found")
        mock_temp_file.return_value.__enter__.return_value.name = "/tmp/partial.wav"
        recorder = Recorder(device="default")

        with pytest.raises(MicrophoneNotFoundError):
            recorder.start_recording()

        mock_unlink.assert_called_once_with("/tmp/partial.wav")

    def test_stop_recording_terminates_process_before_joining_reader(self):
        """Terminating arecord unblocks stdout before the reader thread joins."""
        recorder = Recorder(device="default")
        events = []
        process = MagicMock()
        process.poll.return_value = None
        process.terminate.side_effect = lambda: events.append("terminate")
        process.wait.side_effect = lambda timeout: events.append("wait")
        thread = MagicMock()
        thread.join.side_effect = lambda timeout: events.append("join")
        file_handle = MagicMock()
        file_handle.tell.return_value = 44
        recorder._process = process
        recorder._level_monitor_thread = thread
        recorder._audio_file_handle = file_handle

        recorder.stop_recording()

        assert events.index("terminate") < events.index("join")
        process.wait.assert_called_once_with(timeout=2)
        thread.join.assert_called_once_with(timeout=1)

    def test_stop_recording_kills_process_after_termination_timeout(self):
        """A stuck arecord process is killed instead of hanging shutdown."""
        recorder = Recorder(device="default")
        process = MagicMock()
        process.poll.return_value = None
        process.wait.side_effect = [
            subprocess.TimeoutExpired(["arecord"], 2),
            None,
        ]
        recorder._process = process

        recorder.stop_recording()

        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        assert process.wait.call_count == 2

    def test_stop_recording_closes_file_after_header_update_fails(self):
        """WAV finalization failures must not leak the recording file handle."""
        recorder = Recorder(device="default")
        file_handle = MagicMock()
        file_handle.tell.return_value = 44
        file_handle.seek.side_effect = OSError("disk failure")
        recorder._audio_file_handle = file_handle

        assert recorder.stop_recording() is False

        file_handle.close.assert_called_once()
        assert recorder._audio_file_handle is None

    def test_discard_recording_removes_file_when_stopping_fails(self):
        """A failed recorder teardown cannot leave a temporary WAV behind."""
        recorder = Recorder(device="default")

        with (
            patch.object(
                recorder, "stop_recording", side_effect=OSError("disk failure")
            ),
            patch("voice_to_text.recorder.os.unlink") as mock_unlink,
        ):
            recorder._discard_recording("/tmp/partial.wav")

        mock_unlink.assert_called_once_with("/tmp/partial.wav")

    def test_stop_recording_closes_stdout_after_reader_stops(self):
        """The process stream is not closed while its reader could hold it."""
        recorder = Recorder(device="default")
        events = []
        process = MagicMock()
        process.poll.return_value = None
        process.terminate.side_effect = lambda: events.append("terminate")
        process.wait.side_effect = lambda timeout: events.append("wait")
        process.stdout.close.side_effect = lambda: events.append("stdout_close")
        thread = MagicMock()
        thread.join.side_effect = lambda timeout: events.append("join")
        thread.is_alive.return_value = False
        recorder._process = process
        recorder._level_monitor_thread = thread

        recorder.stop_recording()

        assert events.index("join") < events.index("stdout_close")

    def test_reader_drains_buffered_audio_after_recording_stops(self):
        """Audio already in the pipe is retained during recorder shutdown."""
        recorder = Recorder(device="default")
        process = MagicMock()
        process.stdout = io.BytesIO(b"\x01\x00\x02\x00")
        audio_file = MagicMock()
        audio_file.tell.return_value = 48
        recorder._process = process
        recorder._audio_file_handle = audio_file
        recorder._monitoring = False
        recorder._draining_audio = True

        recorder._read_audio_stream()

        audio_file.write.assert_any_call(b"\x01\x00\x02\x00")

    def test_stop_recording_fails_when_reader_cannot_write_audio(self):
        """A partial WAV is rejected when its reader encounters an I/O error."""
        recorder = Recorder(device="default")
        process = MagicMock()
        process.stdout = io.BytesIO(b"\x01\x00")
        audio_file = MagicMock()
        audio_file.write.side_effect = OSError("disk failure")
        audio_file.tell.return_value = 44
        recorder._process = process
        recorder._audio_file_handle = audio_file
        recorder._monitoring = True
        recorder._read_audio_stream()
        recorder._level_monitor_thread = MagicMock()
        recorder._level_monitor_thread.is_alive.return_value = False

        assert recorder.stop_recording() is False

    def test_stop_recording_returns_without_waiting_for_blocked_reader(self):
        """A blocked audio write cannot make recorder shutdown hang."""
        recorder = Recorder(device="default")
        write_started = threading.Event()
        release_write = threading.Event()

        class BlockingAudioFile:
            def __init__(self) -> None:
                self._block_next_write = True
                self.closed = False

            def write(self, data: bytes) -> None:
                if self._block_next_write:
                    self._block_next_write = False
                    write_started.set()
                    release_write.wait(timeout=5)

            def tell(self) -> int:
                return 48

            def seek(self, offset: int) -> None:
                pass

            def close(self) -> None:
                self.closed = True

        process = MagicMock()
        process.poll.return_value = None
        process.stdout = io.BytesIO(b"\x01\x00\x02\x00")
        audio_file = BlockingAudioFile()
        recorder._process = process
        recorder._audio_file_handle = audio_file
        recorder._monitoring = True
        reader = threading.Thread(target=recorder._read_audio_stream)
        recorder._level_monitor_thread = reader
        reader.start()
        assert write_started.wait(timeout=2)

        start_time = time.monotonic()
        assert recorder.stop_recording() is False
        assert time.monotonic() - start_time < 1.5

        release_write.set()
        reader.join(timeout=2)
        assert not reader.is_alive()
        assert audio_file.closed


class TestTranscriberErrorHandling:
    def test_transcriber_error_exception(self):
        with pytest.raises(TranscriberError):
            raise TranscriberError("Test error")

    def test_model_download_error(self):
        with pytest.raises(ModelDownloadError):
            raise ModelDownloadError("Download failed")

    def test_model_load_error(self):
        with pytest.raises(ModelLoadError):
            raise ModelLoadError("Load failed")

    @patch("voice_to_text.transcriber.WhisperModel")
    @patch("voice_to_text.transcriber.os.path.exists")
    @patch("voice_to_text.transcriber.os.path.getsize")
    def test_transcribe_file_not_found(self, mock_getsize, mock_exists, mock_whisper):
        mock_exists.return_value = False
        mock_getsize.return_value = 1000

        transcriber = Transcriber()
        config = Config()
        success, text = transcriber.transcribe("/tmp/nonexistent.wav", config)

        assert success is False
        assert text == ""

    @patch("voice_to_text.transcriber.WhisperModel")
    @patch("voice_to_text.transcriber.os.path.exists")
    @patch("voice_to_text.transcriber.os.path.getsize")
    def test_transcribe_empty_file(self, mock_getsize, mock_exists, mock_whisper):
        mock_exists.return_value = True
        mock_getsize.return_value = 0

        transcriber = Transcriber()
        config = Config()
        success, text = transcriber.transcribe("/tmp/empty.wav", config)

        assert success is False
        assert text == ""

    @patch("voice_to_text.transcriber.WhisperModel")
    def test_load_model_success(self, mock_whisper):
        mock_model = MagicMock()
        mock_whisper.return_value = mock_model

        transcriber = Transcriber()
        success, message = transcriber.load_model()

        assert success is True

    @patch("voice_to_text.transcriber.WhisperModel")
    def test_load_model_download_error(self, mock_whisper):
        mock_whisper.side_effect = OSError("No such file or directory")

        transcriber = Transcriber()
        success, message = transcriber.load_model()

        assert success is False
        assert "Download" in message
