"""Preview the caption changes a re-segmentation run would apply."""
from i18n import tr
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QLabel,
    QTreeWidget, QTreeWidgetItem, QDialogButtonBox)


class ResegmentDialog(QDialog):
    """Show merge groups or full-session re-segmentation before writing."""

    def __init__(self, groups=None, parent=None, *, new_rows=None, old_count=0, engine_label=''):
        super().__init__(parent)
        self.setWindowTitle(tr('重新分句预览'))
        self.resize(860, 520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        if new_rows is not None:
            note = QLabel(
                tr('将忽略原有标点与断句重新切分（{0} 条 → {1} 条，引擎：{2}）。执行后将重新翻译，并可在历史记录中撤销。')
                .format(old_count, len(new_rows), engine_label)
            )
            note.setWordWrap(True)
            note.setObjectName('muted')
            layout.addWidget(note)
            self.tree = QTreeWidget()
            self.tree.setColumnCount(2)
            self.tree.setHeaderLabels([tr('序号'), tr('重划后字幕')])
            self.tree.setRootIsDecorated(False)
            for idx, item_row in enumerate(new_rows, 1):
                s = max(0, int(item_row.get('start_ms', 0)) // 1000)
                stamp = f'#{idx} ({s // 60:02d}:{s % 60:02d})'
                self.tree.addTopLevelItem(QTreeWidgetItem([stamp, item_row['text']]))
            self.tree.resizeColumnToContents(0)
            layout.addWidget(self.tree, 1)
            ok_text = tr('应用重新分句并重译')
        else:
            note = QLabel(tr('以下相邻字幕会被合并为一句；合并后这些句子的译文会重新翻译，其余字幕不变。执行后可在历史记录中撤销。'))
            note.setWordWrap(True)
            note.setObjectName('muted')
            layout.addWidget(note)
            self.tree = QTreeWidget()
            self.tree.setColumnCount(2)
            self.tree.setHeaderLabels([tr('原字幕'), tr('合并后')])
            self.tree.setRootIsDecorated(True)
            for group in (groups or []):
                item = QTreeWidgetItem([tr('{0} 条').format(len(group['rows'])), group['text']])
                for row in group['rows']:
                    item.addChild(QTreeWidgetItem([row.get('en') or '', '']))
                self.tree.addTopLevelItem(item)
            self.tree.expandAll()
            self.tree.resizeColumnToContents(0)
            layout.addWidget(self.tree, 1)
            ok_text = tr('合并并重新翻译')
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr('取消'))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
