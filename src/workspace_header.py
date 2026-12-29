"""Event-driven header reflow: wide, compact single row, or tight two rows."""
from PySide6.QtCore import QEvent,Qt,Signal
from PySide6.QtWidgets import QWidget,QGridLayout,QSizePolicy


class WorkspaceHeader(QWidget):
    modeChanged=Signal(str)
    def __init__(self,title,controls,status,parent=None,selection=None,translation=None,configure=None):
        super().__init__(parent)
        self.setObjectName('workspaceHeader')
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.title_group=title;self.controls=controls;self.status=status
        self.selection=selection;self.translation=translation;self.configure=configure
        self.narrow=None;self.layout_mode=None;self._configured=None
        self._wide_required=None;self._compact_required=None;self._adapting=False
        self.grid=QGridLayout(self);self.grid.setContentsMargins(0,0,0,0)
        self.grid.setHorizontalSpacing(10);self.grid.setVerticalSpacing(4)
        self._configure('wide');self._apply('wide')

    def parts(self):
        return [widget for widget in (self.title_group,self.selection,self.translation,self.status,self.controls)
            if widget is not None]

    def _invalidate(self):
        for widget in self.parts():
            widget.updateGeometry()
            layout=widget.layout()
            if layout is not None:
                layout.invalidate();layout.activate()
        self.grid.invalidate();self.grid.activate()

    def required_width(self):
        parts=[widget for widget in self.parts() if not widget.isHidden()]
        return sum(widget.sizeHint().width() for widget in parts)+self.grid.horizontalSpacing()*max(0,len(parts)-1)

    def _configure(self,group):
        if self._configured==group:return
        self._configured=group
        if self.configure:self.configure(group)
        self._invalidate()

    def adapt(self):
        if self._adapting or not self.isVisible():return
        self._adapting=True
        try:
            width=self.width()
            if width<=0:return
            if self._wide_required is None:
                self._configured=None;self._compact_required=None
                self._configure('wide')
                required=self.required_width()
                if required<=0:return
                self._wide_required=required
            if width>=self._wide_required:
                self._configure('wide');mode='wide'
            else:
                self._configure('compact')
                if self._compact_required is None:self._compact_required=self.required_width()
                mode='compact' if width>=self._compact_required else 'tight'
            self._apply(mode)
        finally:
            self._adapting=False

    def invalidate_thresholds(self):
        self._wide_required=None;self._compact_required=None;self._configured=None;self.layout_mode=None

    def showEvent(self,event):
        super().showEvent(event)
        self.adapt()

    def _apply(self,mode):
        if self.layout_mode==mode:return
        previous=self.layout_mode;self.layout_mode=mode;self.narrow=mode!='wide'
        self.grid.setHorizontalSpacing(10 if mode=='wide' else 4)
        for widget in self.parts():self.grid.removeWidget(widget)
        for column in range(self.grid.columnCount()):self.grid.setColumnStretch(column,0)
        for row in range(self.grid.rowCount()):
            self.grid.setRowStretch(row,0);self.grid.setRowMinimumHeight(row,0)
        if mode in ('wide','compact'):
            self.grid.addWidget(self.title_group,0,0,Qt.AlignmentFlag.AlignVCenter)
            if self.selection is not None:self.grid.addWidget(self.selection,0,1,Qt.AlignmentFlag.AlignVCenter)
            if self.translation is not None:self.grid.addWidget(self.translation,0,2,Qt.AlignmentFlag.AlignVCenter)
            self.grid.setColumnStretch(3,1)
            self.grid.addWidget(self.status,0,4,Qt.AlignmentFlag.AlignVCenter)
            self.grid.addWidget(self.controls,0,5,Qt.AlignmentFlag.AlignVCenter)
        else:
            # Tight windows keep selectors and actions on one compact row each.
            self.grid.addWidget(self.title_group,0,0,Qt.AlignmentFlag.AlignVCenter)
            if self.selection is not None:self.grid.addWidget(self.selection,0,1,Qt.AlignmentFlag.AlignVCenter)
            if self.translation is not None:self.grid.addWidget(self.translation,0,2,Qt.AlignmentFlag.AlignVCenter)
            self.grid.setColumnStretch(3,1)
            self.grid.addWidget(self.status,1,0,Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
            self.grid.addWidget(self.controls,1,1,1,3,Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
        self.grid.invalidate();self.grid.activate();self.updateGeometry()
        parent=self.parentWidget()
        if parent is not None and parent.layout() is not None:parent.layout().invalidate();parent.layout().activate()
        if previous is not None and previous!=mode:self.modeChanged.emit(mode)

    def resizeEvent(self,event):
        super().resizeEvent(event);self.adapt()

    def event(self,event):
        result=super().event(event)
        if hasattr(self,'grid'):
            kind=event.type()
            if kind in (QEvent.Type.FontChange,QEvent.Type.StyleChange):
                self._wide_required=None;self._compact_required=None;self._configured=None
                self.adapt()
            elif kind==QEvent.Type.LayoutRequest and not self._adapting:
                self.adapt()
        return result
