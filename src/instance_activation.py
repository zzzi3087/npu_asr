"""User-scoped local activation, so reopening the EXE restores a hidden window."""
import hashlib
import time
from PySide6.QtCore import QObject,QTimer
from PySide6.QtNetwork import QLocalServer,QLocalSocket
from app_paths import DATA


def activation_name():
    return 'LiveCaptions-'+hashlib.sha256(str(DATA.resolve()).casefold().encode('utf-8')).hexdigest()[:24]


def activate_existing(name=None):
    socket=QLocalSocket();socket.connectToServer(name or activation_name())
    if not socket.waitForConnected(1000):return False
    socket.write(b'SHOW');socket.flush()
    write_deadline=time.monotonic()+0.5
    while socket.bytesToWrite() and time.monotonic()<write_deadline:
        remaining=max(1,int((write_deadline-time.monotonic())*1000))
        if not socket.waitForBytesWritten(remaining):break
    received=bytearray()
    read_deadline=time.monotonic()+1.2
    while len(received)<2 and time.monotonic()<read_deadline:
        if socket.bytesAvailable():
            received.extend(bytes(socket.readAll()))
            continue
        remaining=max(1,int((read_deadline-time.monotonic())*1000))
        if not socket.waitForReadyRead(remaining):break
    acknowledged=bytes(received)==b'OK'
    socket.disconnectFromServer();return bool(acknowledged)


class InstanceActivation(QObject):
    def __init__(self,window,name=None):
        super().__init__(window);self.window=window;self.name=name or activation_name()
        self.clients=set();self._handled=set();self._timers={}
        self.server=QLocalServer(self)
        self.server.setMaxPendingConnections(4)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        # The caller already owns the application lock before removing a stale endpoint.
        QLocalServer.removeServer(self.name)
        self.server.newConnection.connect(self.accept)
        self.listening=self.server.listen(self.name)

    def accept(self):
        while self.server.hasPendingConnections():
            socket=self.server.nextPendingConnection()
            if len(self.clients)>=16:
                socket.abort();socket.deleteLater();continue
            socket.setReadBufferSize(16);self.clients.add(socket)
            timer=QTimer(self,singleShot=True,interval=2000)
            timer.timeout.connect(lambda s=socket:s.abort())
            self._timers[socket]=timer;timer.start()
            socket.readyRead.connect(lambda s=socket:self.receive(s))
            socket.disconnected.connect(lambda s=socket:self.disconnected(s))
            if socket.bytesAvailable():self.receive(socket)
            elif socket.state()!=QLocalSocket.LocalSocketState.ConnectedState:
                self.disconnected(socket)

    def receive(self,socket):
        if socket in self._handled:return
        if bytes(socket.peek(4))==b'SHOW':
            self._handled.add(socket)
            socket.readAll()
            socket.write(b'OK');socket.flush();socket.disconnectFromServer()
            QTimer.singleShot(0,self.window,self.window.restore_from_tray)
        elif socket.bytesAvailable()>=4:
            self._handled.add(socket);socket.disconnectFromServer()

    def disconnected(self,socket):
        timer=self._timers.pop(socket,None)
        if timer is not None:timer.stop();timer.deleteLater()
        self._handled.discard(socket)
        if socket in self.clients:
            self.clients.discard(socket);socket.deleteLater()

    def close(self):
        for socket in tuple(self.clients):
            try:socket.abort()
            except RuntimeError:pass
        for timer in tuple(self._timers.values()):
            try:timer.stop();timer.deleteLater()
            except RuntimeError:pass
        self._timers.clear();self._handled.clear();self.clients.clear()
        try:self.server.close()
        except RuntimeError:pass
