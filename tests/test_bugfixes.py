import asyncio
import json
import threading
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import core.config as app_config
import core.tts_engine as tts_engine
import utils.win_api as win_api
from core.translator import safe_google_translate


class WindowsSpeechTests(unittest.TestCase):
    def test_uses_installed_languages_and_prefers_system_default(self):
        def token(name, languages):
            return SimpleNamespace(Id=name, GetAttribute=Mock(return_value=languages))

        british = token("first", "809")
        taiwanese = token("second", "invalid;404")
        australian = token("default", "C09")
        voice = Mock(Voice=australian)
        voice.GetVoices.return_value = [british, taiwanese, australian]
        tts_engine._select_windows_voice(voice, "Hello")
        self.assertIs(voice.Voice, australian)
        tts_engine._select_windows_voice(voice, "中文")
        self.assertIs(voice.Voice, taiwanese)
        voice.GetVoices.return_value = [taiwanese]
        tts_engine._select_windows_voice(voice, "Hello")
        self.assertIs(voice.Voice, taiwanese)
        voice.GetVoices.return_value = []
        with self.assertRaises(RuntimeError):
            tts_engine._select_windows_voice(voice, "Hello")

    def test_windows_provider_takes_priority_over_hybrid_for_all_lengths(self):
        config = {"AI_TTS_PROVIDER": "windows", "USE_LOCAL_TTS": True}
        with patch.object(tts_engine, "load_app_config", return_value=config), \
             patch.object(tts_engine, "_play_windows_tts") as speak:
            for text in ("你好", "A long selection. " * 10):
                tts_engine.play_voice_worker(text)
                self.assertEqual(speak.call_args.args[:2], (text, config))
            self.assertEqual(speak.call_count, 2)

    def test_system_voice_uses_selected_device_and_purges_on_stop(self):
        voice = Mock()
        voice.GetVoices.return_value = [voice.Voice]
        voice.Voice.GetAttribute.return_value = "404"
        output = Mock()
        output.GetDescription.return_value = "Headphones"
        voice.GetAudioOutputs.return_value = [output]
        voice.WaitUntilDone.side_effect = lambda timeout: tts_engine.stop_tts_playback()
        generation = tts_engine._begin_playback()
        tts_engine._speak_windows(voice, "中文", "Headphones", Mock(), generation)
        voice.GetVoices.assert_called_once_with()
        self.assertIs(voice.AudioOutput, output)
        voice.Speak.assert_called_with("", 3)


class EdgeStreamTests(unittest.TestCase):
    # MPEG-2 Layer III, 24 kHz mono, silent frame.
    frame = bytes.fromhex("fff364c4") + bytes(140)

    def setUp(self):
        self.generation = tts_engine._begin_playback()
        self.addCleanup(tts_engine.clear_tts_audio_cache)
        self.mixer = MagicMock()
        channel = self.mixer.Channel.return_value
        channel.get_queue.return_value = None
        channel.get_busy.return_value = False
        mixer_patch = patch("pygame.mixer", self.mixer)
        mixer_patch.start()
        self.addCleanup(mixer_patch.stop)

    def test_legacy_player_preference_does_not_bypass_streaming(self):
        config = app_config._merge_config({"AUDIO_PLAYER": "external", "USE_LOCAL_TTS": False,
                                           "AI_TTS_PROVIDER": "edge", "AUDIO_OUTPUT_DEVICE": "Headphones"})
        self.assertNotIn("AUDIO_PLAYER", config)
        with patch.object(tts_engine, "load_app_config", return_value=config), \
             patch.object(tts_engine, "_get_cached_tts_bytes", return_value=None), \
             patch.object(tts_engine, "_stream_edge_audio") as stream, \
             patch("edge_tts.Communicate") as communicate:
            tts_engine.play_voice_worker("test stream")
        stream.assert_awaited_once()
        self.assertIs(stream.await_args.args[0], communicate.return_value)
        self.assertEqual(stream.await_args.args[1]["AUDIO_OUTPUT_DEVICE"], "Headphones")

    def test_starts_before_last_packet_and_keeps_every_frame(self):
        playing = threading.Event()
        audio = self.frame * 40

        async def packets():
            yield {"type": "audio", "data": audio[:3001]}
            self.assertTrue(await asyncio.to_thread(playing.wait, 2))
            yield {"type": "audio", "data": audio[3001:]}

        asyncio.run(tts_engine._stream_edge_audio(
            SimpleNamespace(stream=packets), {}, self.generation,
            lambda status: playing.set(), "stream-test"))
        pcm = b"".join(call.kwargs["buffer"] for call in self.mixer.Sound.call_args_list)
        self.assertEqual(len(pcm), 40 * 576 * 2)
        self.assertEqual(tts_engine._get_cached_tts_bytes("stream-test"), audio)
        self.mixer.quit.assert_called_once()

    def test_stop_cancels_waiting_stream_without_caching_partial_audio(self):
        async def packets():
            yield {"type": "audio", "data": self.frame}
            tts_engine.stop_tts_playback()
            await asyncio.sleep(5)

        asyncio.run(asyncio.wait_for(tts_engine._stream_edge_audio(
            SimpleNamespace(stream=packets), {}, self.generation, Mock(), "partial-test"), 2))
        self.assertIsNone(tts_engine._get_cached_tts_bytes("partial-test"))
        self.mixer.Sound.assert_not_called()


class PygameStopPlaybackTests(unittest.TestCase):
    def test_playback_opens_configured_output_device(self):
        mixer = Mock()
        mixer.music.get_busy.return_value = False
        fake_pygame = SimpleNamespace(mixer=mixer)
        with patch.dict("sys.modules", {"pygame": fake_pygame}):
            with patch.object(tts_engine, "load_app_config", return_value={"AUDIO_OUTPUT_DEVICE": "Headphones"}):
                tts_engine._play_audio_file("sample.mp3")

        mixer.init.assert_called_once_with(devicename="Headphones")
        mixer.music.play.assert_called_once()
        mixer.quit.assert_called_once()

    def test_stop_tts_playback_interrupts_active_pygame_loop(self):
        fake_music = MagicMock()
        busy_calls = 0

        def get_busy():
            nonlocal busy_calls
            busy_calls += 1
            if busy_calls == 2:
                tts_engine.stop_tts_playback()
            return busy_calls <= 5

        fake_music.get_busy.side_effect = get_busy
        fake_pygame = SimpleNamespace(
            mixer=SimpleNamespace(
                init=Mock(),
                quit=Mock(),
                music=fake_music,
            )
        )

        generation = tts_engine._begin_playback()
        with patch.dict("sys.modules", {"pygame": fake_pygame}):
            with patch("core.tts_engine.time.sleep"):
                tts_engine._play_audio_file("sample.mp3", generation=generation)

        fake_music.stop.assert_called_once_with()
        fake_music.unload.assert_called_once_with()
        fake_pygame.mixer.quit.assert_called_once_with()

    def test_stale_generation_skips_pygame_playback_before_init(self):
        fake_pygame = SimpleNamespace(
            mixer=SimpleNamespace(
                init=Mock(),
                quit=Mock(),
                music=MagicMock(),
            )
        )
        generation = tts_engine._begin_playback()
        tts_engine.stop_tts_playback()

        with patch.dict("sys.modules", {"pygame": fake_pygame}):
            tts_engine._play_audio_file("sample.mp3", generation=generation)

        fake_pygame.mixer.init.assert_not_called()

    def test_status_sender_emits_reset_for_interrupted_latest_worker_only(self):
        first_signal = Mock()
        second_signal = Mock()

        first_gen = tts_engine._begin_playback()
        first_send = tts_engine._make_status_sender(first_signal, first_gen)
        tts_engine.stop_tts_playback()

        first_send("▶️ 开始朗读...")
        first_signal.emit.assert_not_called()

        first_send("reset")
        first_signal.emit.assert_called_once_with("reset")

        first_signal.reset_mock()
        second_gen = tts_engine._begin_playback()
        second_send = tts_engine._make_status_sender(second_signal, second_gen)

        first_send("reset")
        first_signal.emit.assert_not_called()

        second_send("reset")
        second_signal.emit.assert_called_once_with("reset")


class GoogleTranslateErrorPropagationTests(unittest.TestCase):
    @patch(
        "core.translator.google_translate_text",
        side_effect=RuntimeError("Google 翻译网络连接失败，请稍后重试"),
    )
    def test_safe_google_translate_raises_when_all_translatable_groups_fail(self, _mock_translate):
        with self.assertRaises(RuntimeError) as ctx:
            safe_google_translate("Hello world", source="auto", target="zh-CN")

        self.assertIn("网络连接失败", str(ctx.exception))

    @patch("core.translator.google_translate_text")
    def test_safe_google_translate_keeps_partial_result_when_some_groups_succeed(
        self, mock_translate
    ):
        mock_translate.side_effect = [
            "你好",
            RuntimeError("temporary failure"),
        ]
        source = "Hello\n已有中文段落\nWorld"
        with patch("core.translator.load_app_config", return_value={"TRANSLATION_TARGET": "auto"}):
            result = safe_google_translate(source, source="auto", target="zh-CN")

        self.assertEqual(result, "你好\n已有中文段落\nWorld")


@unittest.skipUnless(win_api.kernel32 is not None, "Windows mutex")
class SingleInstanceMutexTests(unittest.TestCase):
    def setUp(self):
        win_api._instance_mutex_handle = None

    def tearDown(self):
        win_api._instance_mutex_handle = None

    def test_acquire_returns_false_and_closes_handle_when_already_running(self):
        with patch.object(win_api.kernel32, "CreateMutexW", return_value=42) as create_mutex, \
             patch.object(win_api.kernel32, "GetLastError", return_value=win_api.ERROR_ALREADY_EXISTS), \
             patch.object(win_api.kernel32, "CloseHandle") as close_handle:
            acquired = win_api.acquire_single_instance_mutex("Local\\TestMutex")

        self.assertFalse(acquired)
        create_mutex.assert_called_once_with(None, False, "Local\\TestMutex")
        close_handle.assert_called_once_with(42)
        self.assertIsNone(win_api._instance_mutex_handle)

    def test_acquire_and_release_manage_mutex_handle(self):
        with patch.object(win_api.kernel32, "CreateMutexW", return_value=99), \
             patch.object(win_api.kernel32, "GetLastError", return_value=0), \
             patch.object(win_api.kernel32, "CloseHandle") as close_handle:
            self.assertTrue(win_api.acquire_single_instance_mutex("Local\\TestMutex"))
            self.assertEqual(win_api._instance_mutex_handle, 99)

            win_api.release_single_instance_mutex()
            close_handle.assert_called_once_with(99)
            self.assertIsNone(win_api._instance_mutex_handle)


class AtomicConfigSaveTests(unittest.TestCase):
    def test_save_app_config_writes_atomically_and_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg_path = Path(tmp_dir) / "config.json"
            with patch.object(app_config, "CONFIG_FILE", cfg_path), \
                 patch.object(app_config, "USER_DATA_DIR", Path(tmp_dir)):
                app_config.save_app_config({"DOUBAO_API_KEY": "sk-test", "PET_SCALE": 110})

                saved = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["DOUBAO_API_KEY"], "sk-test")
                self.assertEqual(saved["PET_SCALE"], 110)
                self.assertEqual(list(Path(tmp_dir).glob("*.tmp")), [])

    def test_save_app_config_preserves_existing_file_when_dump_fails(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg_path = Path(tmp_dir) / "config.json"
            original = {"DOUBAO_API_KEY": "keep-me", "THEME": "dark"}
            cfg_path.write_text(json.dumps(original), encoding="utf-8")

            with patch.object(app_config, "CONFIG_FILE", cfg_path), \
                 patch.object(app_config, "USER_DATA_DIR", Path(tmp_dir)), \
                 patch("core.config.json.dump", side_effect=OSError("disk full")):
                app_config.save_app_config({"DOUBAO_API_KEY": "lost"})

            preserved = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(preserved, original)
            self.assertEqual(list(Path(tmp_dir).glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
