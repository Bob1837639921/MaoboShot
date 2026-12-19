import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ui.desktop_pet import DesktopPetWindow


class DesktopPetVisibilityTests(unittest.TestCase):
    @patch("ui.desktop_pet.load_app_config", return_value={"PET_ENABLED": True})
    def test_translation_updates_one_bubble_only_after_completion(self, _config):
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
        pet = DesktopPetWindow()
        self.addCleanup(pet.deleteLater)
        self.addCleanup(pet.hide)
        source = "A long selection. " * 10
        with patch.object(pet, "show_bubble", wraps=pet.show_bubble) as show:
            pet.begin_translation(source)
            app.processEvents()
            geometry = pet.geometry()
            for chunk in ("", "第一段"):
                pet.update_translation(dict(google="谷歌结果", doubao=chunk, doubao_loading=True), source)
                app.processEvents()
                self.assertIn("思考中", pet.bubble_title.text())
                self.assertTrue(pet.result_label.isHidden())
                self.assertEqual(pet.geometry(), geometry)

            result = dict(google="谷歌结果", doubao="完整译文" * 60)
            pet.update_translation(result, source)
            app.processEvents()
            show.assert_called_once()
            label = pet.result_label
            self.assertTrue(label.isVisible())
            self.assertEqual(label.text(), result["doubao"])
            self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
            self.assertTrue(pet._bubble_timer.isActive())

            pet.begin_translation(source)
            pet.hide_bubble()
            pet.update_translation(result, source)
            self.assertTrue(pet.bubble.isHidden())

    def test_hidden_pet_does_not_show_translation_bubble(self):
        pet = SimpleNamespace(
            can_show_bubble=False,
            bubble=Mock(),
            _reanchor=Mock(),
            show=Mock(),
            raise_=Mock(),
            _bubble_timer=Mock(),
        )

        DesktopPetWindow.show_bubble(pet, timeout_ms=0)

        pet.bubble.show.assert_not_called()
        pet.show.assert_not_called()

    def test_begin_translation_stays_hidden_when_pet_is_disabled(self):
        pet = SimpleNamespace(
            _enabled=False,
            hide_bubble=Mock(),
            set_state=Mock(),
        )

        DesktopPetWindow.begin_translation(pet, "hello", show_bubble=True)

        pet.hide_bubble.assert_called_once_with()
        pet.set_state.assert_not_called()

    @patch("ui.desktop_pet.save_app_config")
    @patch("ui.desktop_pet.load_app_config", return_value={"PET_ENABLED": True})
    def test_disable_pet_updates_runtime_state_immediately(self, load_config, save_config):
        pet = SimpleNamespace(
            _enabled=True,
            _idle_action_timer=Mock(),
            sprite=Mock(),
            hide_bubble=Mock(),
            hide=Mock(),
            visibility_changed=Mock(),
        )

        DesktopPetWindow.disable_pet(pet)

        self.assertFalse(pet._enabled)
        save_config.assert_called_once_with({"PET_ENABLED": False})
        pet._idle_action_timer.stop.assert_called_once_with()
        pet.sprite.stop_action.assert_called_once_with()
        pet.sprite.pause_animation.assert_called_once_with()
        pet.hide_bubble.assert_called_once_with()
        pet.hide.assert_called_once_with()
        pet.visibility_changed.emit.assert_called_once_with(False)


if __name__ == "__main__":
    unittest.main()
