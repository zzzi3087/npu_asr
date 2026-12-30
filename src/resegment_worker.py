"""Background worker for offline Intel NPU full-session re-segmentation.

Downloads ``punctuate-all-fp16`` on demand via ``model_manager.ensure_model``
(never sending any transcript text to the cloud) and runs 4x overlapping
probability-averaged NPU inference off the Qt UI thread.
"""
import threading
from PySide6.QtCore import QThread, Signal
from i18n import tr
from model_manager import DownloadCancelled, ensure_model, needs_download
from npu_punctuator import MODEL_ID, NPUPunctuator, resegment_session_with_npu


class NPUResegmentWorker(QThread):
    progress = Signal(str, int, int)
    completed = Signal(object, str, bool)  # (new_rows, error, cancelled)

    def __init__(self, rows, language='auto', punctuator=None, parent=None):
        super().__init__(parent)
        self._rows = list(rows)
        self._language = language
        self._punctuator = punctuator or NPUPunctuator()
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        try:
            if needs_download(MODEL_ID):
                def _on_dl(info):
                    stage = info.get('stage', 'download')
                    done = int(info.get('completed', 0))
                    total = max(1, int(info.get('total', 1)))
                    if stage == 'verify':
                        label = tr('正在校验 NPU 标点模型（{0}）…').format(info.get('file', ''))
                    else:
                        mb_d = done / (1024 * 1024)
                        mb_t = total / (1024 * 1024)
                        label = tr('正在下载本地 NPU 标点模型（{0:.0f} / {1:.0f} MB）…').format(mb_d, mb_t)
                    self.progress.emit(label, done, total)

                ensure_model(MODEL_ID, self.cancel_event, _on_dl)
            if self.cancel_event.is_set():
                self.completed.emit(None, '', True)
                return
            self.progress.emit(tr('正在加载 Intel NPU 语义标点模型…'), 0, 0)
            if not self._punctuator._ensure_loaded():
                err = self._punctuator.last_error or tr('Intel NPU 不可用，无法运行本地 AI 重新分句')
                self.completed.emit(None, err, False)
                return

            def _on_infer(done, total):
                self.progress.emit(
                    tr('正在使用 Intel NPU 精校重新分句（{0} / {1} 词）…').format(done, total),
                    done,
                    max(1, total),
                )

            new_rows = resegment_session_with_npu(
                self._rows,
                self._punctuator,
                language=self._language,
                cancel=self.cancel_event,
                progress=_on_infer,
            )
            if self.cancel_event.is_set():
                self.completed.emit(None, '', True)
                return
            if not new_rows:
                self.completed.emit(None, tr('本地 NPU 模型未能生成有效的分句结果'), False)
                return
            self.completed.emit(new_rows, '', False)
        except DownloadCancelled:
            self.completed.emit(None, '', True)
        except Exception as exc:
            self.completed.emit(None, str(exc), False)
