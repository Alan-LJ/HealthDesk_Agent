"""Check masked paste and cancellation paths without reading the user's clipboard."""
import os
import unittest
from unittest.mock import MagicMock, patch

from scripts import ark_key_dialog as gui
from scripts import check_ark_connection as check


class KeyDialogTests(unittest.TestCase):
    def dialog_stub(self):
        dialog = gui.ArkKeyDialog.__new__(gui.ArkKeyDialog)
        dialog.entry = MagicMock()
        dialog.status = MagicMock()
        dialog.clipboard_get = MagicMock(return_value="fresh-test-key")
        return dialog

    def test_paste_reads_clipboard_only_when_requested_and_never_echoes_value(self):
        dialog = self.dialog_stub()
        dialog.clipboard_get.assert_not_called()
        self.assertEqual(dialog.paste_key(), "break")
        dialog.clipboard_get.assert_called_once()
        dialog.entry.insert.assert_called_once_with(0, "fresh-test-key")
        self.assertNotIn("fresh-test-key", str(dialog.status.set.call_args))

    def test_invalid_clipboard_never_enters_widget(self):
        for value in ("", "bad\x16key", "example key", "错误密钥"):
            dialog = self.dialog_stub()
            dialog.clipboard_get.return_value = value
            self.assertEqual(dialog.paste_key(), "break")
            dialog.entry.insert.assert_not_called()
        dialog = self.dialog_stub()
        dialog.clipboard_get.side_effect = gui.tk.TclError("no clipboard")
        self.assertEqual(dialog.paste_key(), "break")
        dialog.entry.insert.assert_not_called()

    def test_dialog_closes_parent_on_cancel_and_success(self):
        for result in (None, "fresh-test-key"):
            with patch.object(gui.tk, "Tk") as root, patch.object(gui, "ArkKeyDialog") as dialog:
                dialog.return_value.result = result
                if result is None:
                    with self.assertRaises(EOFError):gui.read_ark_key_dialog()
                else:self.assertEqual(gui.read_ark_key_dialog(), result)
                root.return_value.destroy.assert_called_once()

    def test_gui_key_is_process_local_and_cancel_never_changes_environment(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "old\x16key"}), \
                patch.object(gui, "read_ark_key_dialog", return_value="fresh-test-key"):
            with check.prompted_ark_key(dialog=True):
                self.assertEqual(os.environ["ARK_API_KEY"], "fresh-test-key")
            self.assertEqual(os.environ["ARK_API_KEY"], "old\x16key")
        with patch.dict(os.environ, {"ARK_API_KEY": "old-key"}), \
                patch.object(gui, "read_ark_key_dialog", side_effect=EOFError):
            with self.assertRaises(EOFError):
                with check.prompted_ark_key(dialog=True):self.fail("cancelled")
            self.assertEqual(os.environ["ARK_API_KEY"], "old-key")

    def test_body_masks_entry_and_binds_ctrl_v(self):
        dialog = self.dialog_stub()
        dialog.attributes = MagicMock()
        with patch.object(gui.tk, "Entry") as entry, patch.object(gui.tk, "Label"), \
                patch.object(gui.tk, "Button") as button, patch.object(gui.tk, "StringVar"):
            dialog.body(MagicMock())
            self.assertEqual(entry.call_args.kwargs["show"], "*")
            self.assertFalse(entry.call_args.kwargs["exportselection"])
            self.assertEqual(button.call_args.kwargs["command"], dialog.paste_key)
            self.assertEqual(entry.return_value.bind.call_args_list[0].args[0], "<Control-v>")


if __name__ == "__main__":
    unittest.main()
