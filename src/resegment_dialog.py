"""Preview the caption merges a re-segmentation run would apply."""
from i18n import tr
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QDialogButtonBox)


class ResegmentDialog(QDialog):
    """Show every merge before anything is written to the session."""

    def __init__(self, groups, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr('重新分句预览'))
        self.resize(920, 560)
        layout = QVBoxLayout(self)
        note = QLabel(tr('以下相邻字幕会被合并为一句；合并后这些句子的译文会重新翻译，其余字幕不变。执行后可在历史记录中撤销。'))
        note.setWordWrap(True)
        note.setObjectName('muted')
        layout.addWidget(note)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([tr('原字幕'), tr('合并后')])
        self.tree.setRootIsDecorated(True)
        for group in groups:
            item = QTreeWidgetItem([tr('{0} 条').format(len(group['rows'])), group['text']])
            for row in group['rows']:
                item.addChild(QTreeWidgetItem([row.get('en') or '', '']))
            self.tree.addTopLevelItem(item)
        self.tree.expandAll()
        self.tree.resizeColumnToContents(0)
        layout.addWidget(self.tree, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr('合并并重新翻译'))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr('取消'))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
