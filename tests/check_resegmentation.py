"""Re-segmentation planning, history merge/backup and the uncertain-mark switch."""
import json, os, sys
from pathlib import Path
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'src'))
folder = TemporaryDirectory(prefix='captions-resegment-')
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['PARAKEET_DATA_DIR'] = str(Path(folder.name) / 'data')

from PySide6.QtWidgets import QApplication
from resegmentation import can_merge, merge_groups
from storage import History, default_settings
from config_io import validate_configuration
from settings_dialog import SettingsDialog
from typography import CaptionFormatter

qt = QApplication([])

# Fragments from a real lecture transcript merge; finished sentences do not.
assert can_merge('and the arm takes many many many', 'many small fast small steps')
assert can_merge('While they intrinsically have', 'the same velocity.')
assert can_merge('But the sloth takes a few large slow steps.', 'and the arm takes many many many')
assert not can_merge('The measurement is complete.', 'We continue with the next run.')
assert not can_merge('The value is 3.14 GeV.', 'The next sample is ready.')

history = History(Path(folder.name) / 'history.sqlite3')
sid = history.create_session('Resegment fixture', {'name': 'p', 'model': 'm'})
texts = ('and the arm takes many many many', 'many small fast small steps.', 'The next sample is ready.')
rows = [history.add(sid, text, index * 1000, index * 1000 + 800, 'done') for index, text in enumerate(texts)]
for ident, zh in zip(rows, ('手臂要迈很多很多', '又小又快的步子。', '下一个样品已就绪。')):
    history.update(ident, 'done', zh)
history.finish(sid)

stored = history.rows(sid)
groups = merge_groups(stored, 'English')
assert len(groups) == 1, groups
assert [row['id'] for row in groups[0]['rows']] == [rows[0], rows[1]]
assert groups[0]['text'] == 'and the arm takes many many many many small fast small steps.'

backup = history.apply_merges(sid, groups)
merged = {row['id']: row for row in history.rows(sid)}
assert len(merged) == 2 and backup
assert merged[rows[0]]['en'] == groups[0]['text']
assert merged[rows[0]]['status'] == 'queued' and merged[rows[0]]['zh'] == ''
assert merged[rows[0]]['start_ms'] == 0 and merged[rows[0]]['end_ms'] == 1800
# Untouched captions keep their translation and status.
assert merged[rows[2]]['zh'] == '下一个样品已就绪。' and merged[rows[2]]['status'] == 'done'
assert rows[1] not in merged

# The backup restores every original row, translation and timestamp.
assert history.latest_backup(sid)
assert history.restore_backup(sid, history.latest_backup(sid)['id'])
restored = {row['id']: row for row in history.rows(sid)}
assert len(restored) == 3
assert restored[rows[1]]['zh'] == '又小又快的步子。' and restored[rows[1]]['status'] == 'done'
assert restored[rows[0]]['en'] == 'and the arm takes many many many'
assert not history.latest_backup(sid)

# The uncertain mark is hidden unless the switch is on.
settings = default_settings()
assert settings['show_uncertain_marks'] is False
assert validate_configuration(settings | {'show_uncertain_marks': True})['show_uncertain_marks'] is True
try:
    validate_configuration(settings | {'show_uncertain_marks': 'yes'})
    raise AssertionError('non-boolean uncertain-mark switch accepted')
except ValueError:
    pass
row = dict(en='Fixture.', zh='', start_ms=0, uncertain=True, status='done')
assert CaptionFormatter({}, settings).show_uncertain is False
assert CaptionFormatter({}, settings | {'show_uncertain_marks': True}).show_uncertain is True

dialog = SettingsDialog(settings)
assert dialog.show_uncertain_marks.isChecked() is False
dialog.show_uncertain_marks.setChecked(True)
assert dialog.draft()['show_uncertain_marks'] is True
dialog.load_draft(settings)
assert dialog.show_uncertain_marks.isChecked() is False
dialog.reject(); dialog.deleteLater()

print(json.dumps({'merge_planning': True, 'merge_and_backup': True, 'restore': True,
    'untouched_captions_preserved': True, 'uncertain_mark_switch': True}, ensure_ascii=False))

# Full re-segmentation strips misleading existing punctuation and supports undo.
from resegmentation import resegment_session_algorithm
from npu_punctuator import resegment_session_with_npu
noisy_rows = [
    {'id': 'n1', 'en': 'So the reason we actually delayed the launch.', 'start_ms': 0, 'end_ms': 2500},
    {'id': 'n2', 'en': 'is that the testing was not finished yet Next week we will revisit the schedule.', 'start_ms': 2600, 'end_ms': 6200},
]
algo_rows = resegment_session_algorithm(noisy_rows, language='English')
assert len(algo_rows) == 2, algo_rows
assert 'delayed the launch is that the testing' in algo_rows[0]['text'], algo_rows
assert algo_rows[1]['text'].lower().startswith('next week'), algo_rows

# Full NPU re-segmentation strips old bad periods and keeps abbreviations like Dr.
class FakeFullPunct:
    def _ensure_loaded(self): return True
    def predict(self, words):
        out = []
        for w in words:
            if w.lower() == 'yet':
                out.append(('yet.', True))
            elif w.lower() == 'schedule':
                out.append(('schedule.', True))
            else:
                out.append((w, False))
        return out
npu_rows = resegment_session_with_npu(noisy_rows, FakeFullPunct(), language='English')
assert npu_rows is not None and len(npu_rows) == 2, npu_rows
assert npu_rows[0]['text'].endswith('yet.'), npu_rows
assert npu_rows[1]['text'] == 'Next week we will revisit the schedule.', npu_rows

# apply_full_resegment + undo restore roundtrip
sid2 = history.create_session('Full resegment fixture', {'name': 'p', 'model': 'm'})
f1 = history.add(sid2, noisy_rows[0]['en'], 0, 2500, 'done')
f2 = history.add(sid2, noisy_rows[1]['en'], 2600, 6200, 'done')
history.update(f1, 'done', '原译一')
history.update(f2, 'done', '原译二')
history.finish(sid2)
assert history.apply_full_resegment(sid2, npu_rows, queued_status='queued')
replaced = history.rows(sid2)
assert len(replaced) == 2 and replaced[0]['en'].endswith('yet.') and replaced[0]['status'] == 'queued'
bk = history.latest_backup(sid2)
assert bk and history.restore_backup(sid2, bk['id'])
restored2 = history.rows(sid2)
assert [r['id'] for r in restored2] == [f1, f2] and restored2[0]['zh'] == '原译一'
print(json.dumps({'full_resegment_algo': True, 'full_resegment_npu': True, 'full_restore': True}))
history.close()
