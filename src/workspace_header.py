"""Keep model, language and display choices together as the pane resizes."""
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QWidget, QGridLayout, QSizePolicy


class WorkspaceHeader(QWidget):
    modeChanged = Signal(str)

    def __init__(self, selection, translation, visibility):
        super().__init__()
        self.setObjectName('workspaceHeader')
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.selection, self.translation, self.visibility = selection, translation, visibility
        self.layout_mode = None
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(6)
        self.grid.setColumnStretch(1, 1)
        self.adapt()

    def adapt(self):
        choices = (self.selection, self.translation, self.visibility)
        widths = [w.sizeHint().width() for w in choices]
        gap = self.grid.horizontalSpacing()
        if self.width() >= sum(widths) + 2 * gap:
            mode = 'compact'
        elif self.width() >= sum(widths[:2]) + gap:
            mode = 'tight'
        else:
            mode = 'stacked'
        if self.layout_mode == mode:
            return
        previous, self.layout_mode = self.layout_mode, mode
        for widget in choices:
            self.grid.removeWidget(widget)
        left, right = Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight
        self.grid.addWidget(self.selection, 0, 0, left)
        if mode == 'compact':
            self.grid.addWidget(self.translation, 0, 1, left)
            self.grid.addWidget(self.visibility, 0, 2, right)
        elif mode == 'tight':
            self.grid.addWidget(self.translation, 0, 1, right)
            self.grid.addWidget(self.visibility, 1, 0, 1, 2, right)
        else:
            self.grid.addWidget(self.translation, 1, 0, 1, 2, left)
            self.grid.addWidget(self.visibility, 2, 0, 1, 2, left)
        self.updateGeometry()
        if previous:
            self.modeChanged.emit(mode)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.adapt()

    def event(self, event):
        result = super().event(event)
        if hasattr(self, 'grid') and event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Show):
            self.adapt()
        return result
