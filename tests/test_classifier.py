"""Unit tests for smart clipboard content classification."""

from __future__ import annotations

import unittest

from backend.classifier import detect_text_category, friendly_app_name, make_auto_title


class TestClassifier(unittest.TestCase):
    def test_url_detection(self) -> None:
        cat, lang = detect_text_category("https://github.com/openai/whisper?tab=readme")
        self.assertEqual(cat, "url")
        self.assertIsNone(lang)

    def test_email_detection(self) -> None:
        cat, _ = detect_text_category("alex.smith@example.com")
        self.assertEqual(cat, "email")

    def test_color_detection(self) -> None:
        self.assertEqual(detect_text_category("#818cf8")[0], "color")
        self.assertEqual(detect_text_category("rgba(99, 102, 241, 0.8)")[0], "color")

    def test_json_detection(self) -> None:
        cat, lang = detect_text_category('{"name": "ClipVault", "permanent": true}')
        self.assertEqual(cat, "json")
        self.assertEqual(lang, "json")

    def test_code_detection(self) -> None:
        py_code = "def greet(name):\n    print(f'Hello, {name}!')\n"
        self.assertEqual(detect_text_category(py_code), ("code", "python"))

        js_code = "const sum = (a, b) => {\n  return a + b;\n};\nconsole.log(sum(1, 2));"
        self.assertEqual(detect_text_category(js_code), ("code", "javascript"))

        sql_code = "SELECT id, title FROM items WHERE pinned = 1;"
        self.assertEqual(detect_text_category(sql_code), ("code", "sql"))

    def test_plain_text(self) -> None:
        cat, lang = detect_text_category("Remember to buy coffee beans and milk tomorrow morning.")
        self.assertEqual(cat, "text")
        self.assertIsNone(lang)

    def test_auto_title_and_app_name(self) -> None:
        self.assertEqual(make_auto_title("files", "files", "", ["report.pdf", "img.png"]), "report.pdf (+1 more)")
        self.assertEqual(friendly_app_name("Code.exe"), "VS Code")
        self.assertEqual(friendly_app_name("msedge.exe"), "Edge")
        self.assertEqual(friendly_app_name("explorer.exe"), "File Explorer")


if __name__ == "__main__":
    unittest.main()
