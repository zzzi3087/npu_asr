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
history.close()
