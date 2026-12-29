"""Event-driven, transparent outlined captions. No frame loop or animation."""
from i18n import tr
import math
from collections import OrderedDict
from PySide6.QtCore import Qt,Signal,QTimer,QPointF,QEvent
from PySide6.QtGui import (QGuiApplication,QPainter,QPainterPath,QPen,QColor,QImage,QFont,QFontMetricsF,
    QTextLayout,QTextOption,QTransform)
from PySide6.QtWidgets import QWidget,QMenu
from desktop_caption_config import normalize_desktop_captions
from caption_visibility import visible_caption_pair

SAMPLE_PAIRS=(('This is a sample caption.',tr('这是一条示例字幕。')),
              ('The quick brown fox jumps over the lazy dog.',tr('敏捷的棕色狐狸跳过了懒狗。')))


class DesktopCaptions(QWidget):
    position_changed=Signal(object)
    enabled_requested=Signal(bool)
    locked_requested=Signal(bool)
    settings_requested=Signal()

    def __init__(self,options=None):
        flags=Qt.WindowType.Tool|Qt.WindowType.FramelessWindowHint|Qt.WindowType.WindowDoesNotAcceptFocus
        super().__init__(None,flags)
        self.setObjectName('desktopCaptionOverlay')
        self.setWindowTitle(tr('桌面字幕'))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAutoFillBackground(False);self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setStyleSheet('QWidget#desktopCaptionOverlay { background: transparent; border: none; }')
        self.options={};self.pairs=();self.preview=False;self._pending=False;self._building=False;self._shutdown=False
        self.partial='';self.live_active=False
        self.show_source=self.show_translation=True
        self._key=None;self._image=QImage();self._pairs_key=None;self._pairs_image=QImage();self._pairs_height=0;self._pairs_scale=1.
        self._glyphs=OrderedDict();self._drag=None
        self.adjusting=False
        self._refresh_timer=QTimer(self,singleShot=True,interval=0)
        self._refresh_timer.timeout.connect(self._rebuild)
        self._adjust_timeout=QTimer(self,singleShot=True,interval=20000)
        self._adjust_timeout.timeout.connect(self.end_adjustment)
        self.rebuild_count=0;self.paint_count=0
        self._watched_screens=set()
        for screen in QGuiApplication.screens():self._watch_screen(screen)
        self.configure(options)
        app=QGuiApplication.instance()
        if app is not None:
            app.screenAdded.connect(self._screen_changed)
            app.screenRemoved.connect(self._screen_removed)

    def configure(self,options,preview=False):
        options=normalize_desktop_captions(options)
        old=self.options;self.options=options;self.preview=preview
        if not options['enabled'] or old.get('locked')!=options['locked']:
            self._drag=None;self.adjusting=False;self._adjust_timeout.stop()
        passthrough=self.options['locked'] and not self.adjusting
        flags=self.windowFlags()
        new_flags=flags
        if options['topmost']:new_flags|=Qt.WindowType.WindowStaysOnTopHint
        else:new_flags&=~Qt.WindowType.WindowStaysOnTopHint
        if passthrough:new_flags|=Qt.WindowType.WindowTransparentForInput
        else:new_flags&=~Qt.WindowType.WindowTransparentForInput
        if new_flags!=flags:
            was_visible=self.isVisible()
            self.setWindowFlags(new_flags)
            if was_visible and options['enabled']:self.show()
        self._sync_cursor(passthrough)
        self.request_refresh()

    def _sync_cursor(self,passthrough=None):
        if passthrough is None:passthrough=self.options['locked'] and not self.adjusting
        if passthrough:self.unsetCursor()
        else:self.setCursor(Qt.CursorShape.ClosedHandCursor if self._drag is not None else Qt.CursorShape.OpenHandCursor)

    def _sync_input(self):
        passthrough=self.options['locked'] and not self.adjusting
        if bool(self.windowFlags() & Qt.WindowType.WindowTransparentForInput)!=passthrough:
            was_visible=self.isVisible()
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput,passthrough)
            if was_visible and self.options['enabled']:self.show()
        self._sync_cursor(passthrough)

    def begin_adjustment(self):
        if self._shutdown or not self.options['enabled']:return
        self.adjusting=True;self._sync_input();self._adjust_timeout.start()
        self.request_refresh()

    def end_adjustment(self):
        if not self.adjusting:return
        self._adjust_timeout.stop();self.adjusting=False;self._drag=None
        self._sync_input();self.request_refresh()

    def set_pairs(self,pairs):
        pairs=tuple((str(en).strip()[:8192],str(zh).strip()[:8192]) for en,zh in pairs)
        if pairs==self.pairs:return
        self.pairs=pairs;self.request_refresh()

    def set_visibility(self,show_source,show_translation):
        flags=bool(show_source),bool(show_translation)
        if flags==(self.show_source,self.show_translation):return
        self.show_source,self.show_translation=flags;self.request_refresh()

    def set_partial(self,text,active=True):
        text=str(text).strip()[:8192];active=bool(active)
        if (text,active)==(self.partial,self.live_active):return
        prev_active=self.live_active
        self.partial=text;self.live_active=active
        if self.options['preview_enabled'] or (active!=prev_active and not self.options['locked']):
            self.request_refresh()

    def request_refresh(self):
        if self._shutdown:return
        if not self.options['enabled']:
            self._refresh_timer.stop();self._pending=False
            self.hide();return
        if not self._pending:
            self._pending=True;self._refresh_timer.start(0)

    def _screen(self):
        screens=QGuiApplication.screens()
        selected=next((s for s in screens if s.name()==self.options['screen']),None)
        if selected is None and self.options['x'] is not None and self.options['bottom'] is not None:
            selected=QGuiApplication.screenAt(QPointF(self.options['x'],self.options['bottom']-1).toPoint())
        return selected or QGuiApplication.primaryScreen()

    def _screen_removed(self,screen):
        self._watched_screens.discard(screen)
        try:screen.availableGeometryChanged.disconnect(self._screen_changed)
        except (TypeError,RuntimeError):pass
        if not self._shutdown:self._key=None;self.request_refresh()

    def _screen_changed(self,*_):
        for screen in QGuiApplication.screens():self._watch_screen(screen)
        if not self._shutdown:self._key=None;self.request_refresh()

    def _watch_screen(self,screen):
        if screen not in self._watched_screens:
            self._watched_screens.add(screen)
            screen.availableGeometryChanged.connect(self._screen_changed)

    def _font(self,kind):
        font=QFont(self.options[kind+'_font']);font.setPixelSize(self.options[kind+'_size']);font.setBold(self.options['bold'])
        return font

    def _glyph_path(self,raw,index):
        key=(raw.familyName(),raw.styleName(),raw.pixelSize(),raw.weight(),raw.style(),index)
        path=self._glyphs.get(key)
        if path is None:
            path=raw.pathForGlyph(index);self._glyphs[key]=path
            if len(self._glyphs)>1024:self._glyphs.popitem(last=False)
        else:self._glyphs.move_to_end(key)
        return path

    def _text_path(self,text,font,width,max_lines=None):
        if not text:return QPainterPath(),QFontMetricsF(font).height()
        text=text.replace('\r','').replace('\n','\u2028')
        def layout_text(value):
            layout=QTextLayout(value,font);option=QTextOption(Qt.AlignmentFlag.AlignHCenter)
            option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere);layout.setTextOption(option)
            layout.beginLayout();lines=[];y=0.
            for _ in range(max_lines or self.options['max_lines']):
                line=layout.createLine()
                if not line.isValid():break
                line.setLineWidth(width);line.setPosition(QPointF(0,y));lines.append(line)
                y+=line.height()*self.options['line_height']
            layout.endLayout();return layout,lines
        layout,lines=layout_text(text)
        if not lines:return QPainterPath(),0.
        # QTextLine offsets are UTF-16 units, including astral math/emoji glyphs.
        encoded=text.encode('utf-16-le');last=lines[-1]
        if (last.textStart()+last.textLength())*2<len(encoded):
            offset=last.textStart()*2
            prefix=encoded[:offset].decode('utf-16-le')
            tail=encoded[offset:].decode('utf-16-le').replace('\u2028',' ')
            tail=QFontMetricsF(font).elidedText(tail,Qt.TextElideMode.ElideRight,width)
            layout,lines=layout_text(prefix+tail)
        path=QPainterPath()
        for run in layout.glyphRuns():
            raw=run.rawFont()
            for index,position in zip(run.glyphIndexes(),run.positions()):
                transform=QTransform.fromTranslate(position.x(),position.y())
                path.addPath(transform.map(self._glyph_path(raw,index)))
        return path,lines[-1].y()+lines[-1].height()

    def _rebuild(self):
        self._pending=False
        if self._shutdown or not self.options['enabled']:self.hide();return
        if self._drag is not None:return
        pairs=self.pairs[-self.options['sentence_count']:]
        sample=self.preview or (not self.options['locked'] and not self.live_active)
        if not pairs and sample:
            pairs=tuple(visible_caption_pair(source,translation,self.show_source,self.show_translation)
                for source,translation in SAMPLE_PAIRS[-self.options['sentence_count']:])
        pairs=tuple(pair for pair in pairs if any(pair))
        live=self.partial if self.live_active else ('This sentence is still being recognized.' if sample else '')
        if not self.show_source:live=''
        if not self.options['preview_enabled']:live=''
        movable=self.adjusting or not self.options['locked']
        if not pairs and not live:
            if self.adjusting:live=tr('拖动这行文字调整位置')
            else:self.hide();return
        screen=self._screen()
        if screen is None:
            self.hide();return
        area=screen.availableGeometry()
        width=min(self.options['width'],max(160,area.width()-32));max_height=max(80,area.height()-32)
        dpr=self.devicePixelRatioF()
        drawing=tuple((k,v) for k,v in self.options.items() if k not in ('enabled','topmost','screen','x','bottom'))
        pairs_drawing=tuple((k,v) for k,v in drawing if not k.startswith('preview_'))
        key=(pairs,live,drawing,width,max_height,dpr,self.adjusting)
        self._building=True
        try:
            if key!=self._key:
                padding=12+self.options['outline_width']
                pen=QPen(QColor(self.options['outline_color']),2*self.options['outline_width'],Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin)
                def draw_block(painter,path,color,top,scale):
                    painter.save();painter.translate(padding,top)
                    if movable:
                        halo=QPen(QColor(0,0,0,1),pen.widthF()+6/scale,
                            Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin)
                        painter.strokePath(path,halo)
                    if self.options['outline_width']:painter.strokePath(path,pen)
                    painter.fillPath(path,color);painter.restore()
                # Cache confirmed bilingual pairs separately so partial ASR ticks
                # only lay out and rasterize the single preview line.
                pairs_key=(pairs,pairs_drawing,width,dpr,movable)
                if pairs_key!=self._pairs_key:
                    py=padding;pair_blocks=[]
                    for n,(source,translation) in enumerate(pairs):
                        if n:py+=self.options['sentence_gap']
                        previous=False
                        for kind,text in [('source',source),('translation',translation)]:
                            if not text:continue
                            if previous:py+=self.options['bilingual_gap']
                            path,height=self._text_path(text,self._font(kind),width-2*padding)
                            pair_blocks.append((path,QColor(self.options[kind+'_color']),py));py+=height
                            previous=True
                    self._pairs_height=py if pair_blocks else 0.
                    if pair_blocks:
                        p_natural=math.ceil(py+padding)
                        p_image=QImage(math.ceil(width*dpr),math.ceil(p_natural*dpr),QImage.Format.Format_ARGB32_Premultiplied)
                        p_image.setDevicePixelRatio(dpr);p_image.fill(Qt.GlobalColor.transparent)
                        p_painter=QPainter(p_image);p_painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                        for path,color,top in pair_blocks:
                            draw_block(p_painter,path,color,top,1.)
                        p_painter.end()
                        self._pairs_image=p_image
                    else:
                        self._pairs_image=QImage()
                    self._pairs_key=pairs_key
                y=self._pairs_height if self._pairs_height else padding
                live_block=None
                if live:
                    if pairs:y+=self.options['preview_gap']
                    path,height=self._text_path(live,self._font('preview'),width-2*padding,max_lines=1)
                    live_block=(path,QColor(self.options['preview_color']),y);y+=height
                natural_height=math.ceil(y+padding);scale=min(1.,max_height/natural_height)
                height=math.ceil(natural_height*scale)
                image=QImage(math.ceil(width*dpr),math.ceil(height*dpr),QImage.Format.Format_ARGB32_Premultiplied)
                image.setDevicePixelRatio(dpr);image.fill(Qt.GlobalColor.transparent)
                painter=QPainter(image);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.translate(width*(1-scale)/2,0);painter.scale(scale,scale)
                if not self._pairs_image.isNull():
                    painter.drawImage(QPointF(0,0),self._pairs_image)
                if live_block is not None:
                    draw_block(painter,live_block[0],live_block[1],live_block[2],scale)
                painter.end();self._image=image;self._key=key;self.rebuild_count+=1
                self.resize(width,height);self.update()
            x=self.options['x'];bottom=self.options['bottom']
            x=area.x()+(area.width()-self.width())//2 if x is None else x
            bottom=area.bottom()+1-64 if bottom is None else bottom
            x=max(area.left(),min(x,area.right()+1-self.width()))
            top=max(area.top(),min(bottom-self.height(),area.bottom()+1-self.height()))
            self.move(int(x),int(top))
            if not self.isVisible():self.show()
        finally:self._building=False

    def paintEvent(self,event):
        self.paint_count+=1
        painter=QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        if not self._image.isNull():
            painter.setClipRect(event.rect())
            painter.drawImage(QPointF(0,0),self._image)
        else:
            painter.fillRect(event.rect(),Qt.GlobalColor.transparent)

    def event(self,event):
        result=super().event(event)
        kind=event.type()
        if kind==QEvent.Type.DevicePixelRatioChange and hasattr(self,'_pending'):
            self.request_refresh()
        elif kind in (QEvent.Type.UngrabMouse,QEvent.Type.WindowDeactivate) and getattr(self,'_drag',None) is not None:
            self._drag=None;self._sync_cursor()
        return result

    def hideEvent(self,event):
        if self._drag is not None:
            self._drag=None;self._sync_cursor()
        super().hideEvent(event)

    def mousePressEvent(self,event):
        if (self.adjusting or not self.options['locked']) and event.button()==Qt.MouseButton.LeftButton:
            pixel=event.position()*self._image.devicePixelRatio()
            x,y=math.floor(pixel.x()),math.floor(pixel.y())
            if not self._image.valid(x,y) or self._image.pixelColor(x,y).alpha()==0:
                event.ignore();return
            self._adjust_timeout.stop()
            self._drag=event.globalPosition().toPoint()-self.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor);event.accept()

    def mouseMoveEvent(self,event):
        if self._drag is not None:self.move(event.globalPosition().toPoint()-self._drag);event.accept()

    def mouseReleaseEvent(self,event):
        if self._drag is not None and event.button()==Qt.MouseButton.LeftButton:
            self._drag=None;screen=QGuiApplication.screenAt(event.globalPosition().toPoint()) or self._screen()
            if screen is not None:
                area=screen.availableGeometry()
                x=max(area.left(),min(self.x(),area.right()+1-self.width()))
                y=max(area.top(),min(self.y(),area.bottom()+1-self.height()))
                position=dict(x=x,bottom=y+self.height(),screen=screen.name())
                self.options.update(position)
                self.position_changed.emit(position)
            if self.adjusting:self.end_adjustment()
            else:self._sync_cursor()
            self.request_refresh();event.accept()

    def contextMenuEvent(self,event):
        if self.adjusting:self.end_adjustment();event.accept();return
        if self.options['locked']:return
        menu=QMenu(self)
        try:
            menu.addAction(tr('锁定位置并穿透鼠标')).triggered.connect(lambda:self.locked_requested.emit(True))
            menu.addAction(tr('隐藏桌面字幕')).triggered.connect(lambda:self.enabled_requested.emit(False))
            menu.exec(event.globalPos())
        finally:
            menu.deleteLater()

    def shutdown(self):
        self._shutdown=True;self._pending=False
        self._refresh_timer.stop();self._adjust_timeout.stop()
        app=QGuiApplication.instance()
        if app is not None:
            for sig,slot in ((app.screenAdded,self._screen_changed),(app.screenRemoved,self._screen_removed)):
                try:sig.disconnect(slot)
                except (TypeError,RuntimeError):pass
        for screen in tuple(self._watched_screens):
            try:screen.availableGeometryChanged.disconnect(self._screen_changed)
            except (TypeError,RuntimeError):pass
        self._watched_screens.clear()
        self._glyphs.clear();self._image=QImage();self._pairs_image=QImage()
        self.close()

    def closeEvent(self,event):
        if not self._shutdown:self.enabled_requested.emit(False)
        event.accept()
