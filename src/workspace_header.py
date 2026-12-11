"""Event-driven header reflow for the single toolbar row."""
from PySide6.QtCore import QEvent,Qt
from PySide6.QtWidgets import QWidget,QGridLayout,QSizePolicy


class WorkspaceHeader(QWidget):
    def __init__(self,title,controls,status,parent=None,selection=None,translation=None):
        super().__init__(parent)
        self.setObjectName('workspaceHeader')
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.title_group=title;self.controls=controls;self.status=status
        self.selection=selection;self.translation=translation
        self.narrow=None;self.layout_mode=None
        self.grid=QGridLayout(self);self.grid.setContentsMargins(0,0,0,0)
        self.grid.setHorizontalSpacing(10);self.grid.setVerticalSpacing(4)
        self.adapt()

    def parts(self):
        return [widget for widget in (self.title_group,self.selection,self.translation,self.status,self.controls)
            if widget is not None]

    def required_width(self):
        parts=self.parts()
        return sum(widget.sizeHint().width() for widget in parts)+10*(len(parts)-1)

    def adapt(self):
        mode='wide' if self.width()>=self.required_width() else 'stacked'
        if self.layout_mode==mode:return
        self.layout_mode=mode;self.narrow=mode!='wide'
        for widget in self.parts():self.grid.removeWidget(widget)
        for column in range(self.grid.columnCount()):self.grid.setColumnStretch(column,0)
        self.grid.addWidget(self.title_group,0,0,Qt.AlignmentFlag.AlignVCenter)
        self.grid.addWidget(self.selection,0,1,Qt.AlignmentFlag.AlignVCenter)
        self.grid.addWidget(self.translation,0,2,Qt.AlignmentFlag.AlignVCenter)
        self.grid.setColumnStretch(3,1)
        if mode=='wide':
            self.grid.addWidget(self.status,0,4,Qt.AlignmentFlag.AlignVCenter)
            self.grid.addWidget(self.controls,0,5,Qt.AlignmentFlag.AlignVCenter)
        else:
            # Narrow windows keep the selectors on top and move the actions below.
            self.grid.addWidget(self.status,1,0,1,3,Qt.AlignmentFlag.AlignVCenter)
            self.grid.addWidget(self.controls,1,4,Qt.AlignmentFlag.AlignVCenter)

    def resizeEvent(self,event):
        super().resizeEvent(event);self.adapt()

    def event(self,event):
        result=super().event(event)
        if hasattr(self,'grid') and event.type() in (QEvent.Type.LayoutRequest,QEvent.Type.FontChange,QEvent.Type.StyleChange):self.adapt()
        return result
