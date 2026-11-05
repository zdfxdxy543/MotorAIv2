"""对话记录 record.json：调试详情单独存文件、卡片记录、原子写入（不需要 Qt）。"""
from pathlib import Path
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Generate/ui'))

from core import chat_record as cr  # noqa: E402


class ChatRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_key_keeps_other_keys_and_old_entries(self):
        (self.folder / 'record.json').write_text(json.dumps({
            'main_program': [{'role': 'user', 'text': '你好'}], 'requirement': [{'role': 'user', 'text': 'r'}],
        }, ensure_ascii=False), encoding='utf-8')
        cr.append_entry(self.folder, {'role': 'assistant', 'text': '收到'})
        data = cr.read_record(self.folder)
        self.assertEqual([e['text'] for e in data['main_program']], ['你好', '收到'])
        self.assertEqual(data['requirement'], [{'role': 'user', 'text': 'r'}])
        self.assertEqual(list(self.folder.glob('.record.json.*.tmp')), [])

    def test_debug_entry_file_append_and_read(self):
        entry = cr.new_debug_entry(self.folder, '[progress] 正在编译\r\n第二行')
        self.assertTrue(cr.is_debug_entry(entry))
        self.assertEqual(entry['first_line'], '[progress] 正在编译')
        self.assertTrue(entry['debug_file'].startswith('log/ui/chat_debug/'))
        cr.append_debug_text(self.folder, entry, '第三行')
        self.assertEqual(cr.read_debug_text(self.folder, entry), '[progress] 正在编译\n第二行\n第三行')
        other = cr.new_debug_entry(self.folder, 'x')
        self.assertNotEqual(entry['debug_file'], other['debug_file'])

    def test_long_debug_shows_tail_only(self):
        entry = cr.new_debug_entry(self.folder, 'first')
        for i in range(3000):
            cr.append_debug_text(self.folder, entry, f'line {i:05d} ' + '-' * 40)
        text = cr.read_debug_text(self.folder, entry, limit=8 * 1024)
        self.assertTrue(text.startswith('（内容较长，只显示最后 8 KB'))
        self.assertTrue(text.endswith('line 02999 ' + '-' * 40))
        self.assertNotIn('first', text)

    def test_missing_debug_file(self):
        text = cr.read_debug_text(self.folder, {'kind': 'debug', 'debug_file': 'log/ui/chat_debug/none.log'})
        self.assertIn('不存在', text)

    def test_background_project_debug_joins_last_bubble(self):
        cr.append_entry(self.folder, {'role': 'assistant', 'text': '开始调优'})
        cr.append_debug_for_project(self.folder, '第 1 行')
        cr.append_debug_for_project(self.folder, '第 2 行')
        history = cr.entries(self.folder)
        self.assertEqual(len(history), 2)
        self.assertEqual(cr.read_debug_text(self.folder, history[1]), '第 1 行\n第 2 行')
        cr.append_entry(self.folder, {'role': 'assistant', 'text': '完成'})
        cr.append_debug_for_project(self.folder, '第 3 行')
        self.assertEqual(len(cr.entries(self.folder)), 4)

    def test_card_entries(self):
        entry = cr.load_curve_entry()
        self.assertIsNone(entry['points'])
        self.assertEqual(cr.load_curve_points(entry), [])
        cr.set_load_curve_points(entry, [(0, 0.02), (1000, '0.08')])
        self.assertEqual(entry['points'], [[0.0, 0.02], [1000.0, 0.08]])
        self.assertIn('saved_at', entry)
        self.assertEqual(cr.load_curve_points({'points': [[1, 2], ['bad'], None]}), [(1.0, 2.0)])
        self.assertEqual(cr.tuning_confirm_entry()['status'], 'pending')


if __name__ == '__main__':
    unittest.main()
